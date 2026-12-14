import { Paths } from 'expo-file-system';

import { api, getTripStatus } from '../api/client';
import { accessAllowedState, getAccessContext, session, type AccessContext } from '../auth/session';
import { clearAllSnapshots, clearSnapshot } from '../storage/cache';
import {
  currentServer,
  defaultIo,
  downloadPackage,
  listCopies,
  offlineWorkRunning,
  readableCopies,
  recordReadableRows,
  recoverLegacyPackage,
  removeAll,
  removeTrip,
  removeTripIfIdentity,
  removeTripIfReadable,
  removeTripIfRecorded,
  sweep,
  type CopySummary,
  type Progress,
  type ServerIdentity,
  type StoredCopyRecord,
} from './package';
import { clearAllPrompts, forgetTrip, publishOutcome, resolveAsk } from './prompts';
import {
  applyReconcile,
  planReconcile,
  serverKeyOf,
  type ApplyDeps,
  type ApplyResult,
  type Ask,
  type ReconcileAction,
  type StatusOf,
} from './reconcile';
import { decideAccess } from './access';
import { remindAfter, type RetentionAdvice } from './retention';
import { sqliteStore } from './sqliteStore';
import type { KeepDecision, RetentionChoice } from './types';

export const offlineStore = sqliteStore;

/** Free bytes reported for app data; null only when the platform cannot tell (then the write-time check remains). */
export async function freeBytes(): Promise<number | null> {
  try {
    const n = Paths.availableDiskSpace;
    return Number.isFinite(n) && n >= 0 ? n : null;
  } catch {
    return null;
  }
}

export const downloadTrip = (tripId: string, onProgress?: (p: Progress) => void) =>
  downloadPackage(offlineStore, defaultIo(freeBytes), tripId, onProgress).then((res) => {
    forgetTrip(tripId); // served by the server just now: no open question about it remains
    return res;
  });

/**
 * "Check if this copy is mine" on a locked legacy copy (policy I). Only ever called from that explicit user action,
 * never on sign-in. Nothing is decrypted before the copy is bound; see `recoverLegacyPackage`.
 */
export const recoverLegacyCopy = (tripId: string) =>
  recoverLegacyPackage(offlineStore, tripId, (id) => api.get<unknown>(`/v1/trips/${id}/offline-package`));

/** Removes one trip's copy, saved bookings, key and keep decisions from this device. */
export const removeTripOffline = async (tripId: string): Promise<void> => {
  await removeTrip(offlineStore, tripId);
  resolveAsk(tripId);
};

/**
 * Removes every offline copy (and keep decision) from this device and destroys every key. Works offline. The
 * questions, notices and "Decide later" choices are cleared only once that succeeded: if it fails (e.g. BUSY while
 * a download runs) the copies are still there and so are the questions about them.
 */
export const removeAllOfflineData = async (): Promise<void> => {
  await removeAll(offlineStore);
  clearAllPrompts();
};

export { offlineWorkRunning };

/**
 * After the account was erased on the server ("Delete all my data"): removes from this device only the offline
 * copies the current sign-in may read (decideAccess), with their saved bookings, keys, keep decisions and storage
 * choices, the retired legacy snapshots of those trips and of `alsoTrips` (the account's listed trips), and the
 * questions about them. Copies of other sign-ins or servers, and legacy copies of unknown origin, stay locked on the
 * device (removable through "Remove" on the copy or "Remove all offline copies from this device"). Every removal is
 * attempted. `kept` lists this account's copies that are still on the device (the sign-in changed meanwhile, another
 * operation on the trip was running, or the removal failed): the caller must tell the user (review L-d).
 */
export async function removeAccountOfflineData(alsoTrips: readonly string[] = []): Promise<{ removed: string[]; kept: string[] }> {
  const ctx = getAccessContext();
  const mine = readableCopies(await listCopies(offlineStore)).map((c) => c.tripId);
  const removed: string[] = [];
  const kept: string[] = [];
  for (const tripId of mine) {
    try {
      if ((await removeTripIfReadable(offlineStore, tripId, ctx)) !== 'kept') {
        removed.push(tripId);
        forgetTrip(tripId);
      } else kept.push(tripId);
    } catch {
      kept.push(tripId); // BUSY or a store failure: still on the device
    }
  }
  for (const tripId of new Set([...removed, ...alsoTrips])) await clearSnapshot(tripId).catch(() => undefined);
  return { removed, kept };
}

/**
 * This account's offline copies as they were BEFORE "Delete all my data" sent DELETE /v1/me (privacy review M3):
 * every trip whose stored rows the current sign-in may read, by trip id, package ids and stored identity, with the
 * session generation it was taken in. Nothing is decrypted.
 */
export type AccountCopiesSnapshot = { generation: number; copies: readonly StoredCopyRecord[] };

/**
 * Takes the snapshot and, when the AuthClient cannot tell its credential synchronously, reads it once so that
 * `accountSnapshotCurrent` can check synchronously, right before the request is sent, that the request carries the
 * credential of the identity the snapshot was taken for.
 */
export async function snapshotAccountCopies(): Promise<AccountCopiesSnapshot> {
  const ctx = getAccessContext();
  const copies = await recordReadableRows(offlineStore, ctx);
  if (session.credentialIsVerifiedNow() === null) await session.credentialIsVerified();
  return { generation: ctx.generation, copies };
}

/**
 * Synchronous, so the caller can send DELETE /v1/me in the same tick: false when the sign-in changed since the
 * snapshot, or the credential the request would carry now is definitely not the one the session was verified with.
 * (A session that is locked anyway is left to the request, which is refused before it is sent.)
 */
export function accountSnapshotCurrent(snap: AccountCopiesSnapshot): boolean {
  const ctx = getAccessContext();
  if (ctx.generation !== snap.generation) return false;
  return !accessAllowedState(ctx.state) || session.credentialIsVerifiedNow() !== false;
}

/**
 * Only after the server CONFIRMED the erasure (2xx): removes exactly the snapshotted copies, by stored identity and
 * package ids, whoever is signed in now (removeTripIfRecorded; never decrypts, never touches another identity's or a
 * legacy copy). `removed`: snapshotted copies no longer on the device; `kept`: still on it (another operation on the
 * trip was running, the copy changed meanwhile, or the store or key removal failed) — the caller must say so.
 * The legacy snapshots of the removed trips and of `alsoTrips` go too.
 */
export async function removeSnapshottedCopies(
  snap: AccountCopiesSnapshot,
  alsoTrips: readonly string[] = [],
): Promise<{ removed: string[]; kept: string[] }> {
  const removed: string[] = [];
  const kept: string[] = [];
  for (const rec of snap.copies) {
    try {
      const res = await removeTripIfRecorded(offlineStore, rec);
      if (res === 'changed') kept.push(rec.tripId);
      else {
        removed.push(rec.tripId);
        if (res === 'removed') forgetTrip(rec.tripId);
      }
    } catch {
      kept.push(rec.tripId); // BUSY, or the store or keystore failed: (part of) the copy or its key may remain
    }
  }
  for (const tripId of new Set([...removed, ...alsoTrips])) await clearSnapshot(tripId).catch(() => undefined);
  return { removed, kept };
}

/**
 * After DELETE /v1/me answered 2xx. While the sign-in is still the one the snapshot was taken in, this is
 * `removeAccountOfflineData` (what that sign-in may read now). If the sign-in ended or changed before or during that
 * (rejection, sign-out, account switch), the snapshotted copies not yet removed are removed by stored identity
 * (`removeSnapshottedCopies`); nothing is ever done "for whoever is signed in now" after a change.
 */
export async function removeErasedAccountData(
  snap: AccountCopiesSnapshot,
  alsoTrips: readonly string[] = [],
): Promise<{ removed: string[]; kept: string[] }> {
  const same = () => getAccessContext().generation === snap.generation;
  if (!same()) return removeSnapshottedCopies(snap, alsoTrips);
  const first = await removeAccountOfflineData(alsoTrips);
  if (same()) return first;
  // The sign-in changed during the removal: what it could not remove (or did not list) goes by stored identity.
  const rest = await removeSnapshottedCopies({ ...snap, copies: snap.copies.filter((c) => !first.removed.includes(c.tripId)) });
  const removed = [...new Set([...first.removed, ...rest.removed])];
  const kept = [...new Set([...first.kept, ...rest.kept])].filter((t) => !removed.includes(t));
  return { removed, kept };
}

/**
 * Run at app start. Removes orphaned parts and retires the legacy automatic snapshots (an unencrypted copy written
 * without the user asking; replaced by the user-controlled, encrypted offline package). It never removes an offline
 * copy: a trip's age only leads to a storage recommendation on the trip list (offline/retention.ts).
 */
export async function startupHousekeeping(now: Date = new Date()): Promise<void> {
  try {
    await sweep(offlineStore, now);
  } catch {
    // never block app start; the next start retries
  }
  try {
    await clearAllSnapshots();
  } catch {
    // ignore
  }
}

/**
 * The user's answer to the storage recommendation: "Keep" (asked again after 180 days) or "Decide later" (after 30
 * days), for this package only. Stored only while that package is still the trip's active copy. "Remove" is
 * `removeTripOffline` (this device only; the trip on the server is never deleted).
 */
export async function chooseRetention(advice: Pick<RetentionAdvice, 'tripId' | 'packageId'>, choice: RetentionChoice['choice'], now: Date = new Date()): Promise<void> {
  await offlineStore.putRetentionChoice({
    trip_id: advice.tripId,
    package_id: advice.packageId,
    choice,
    decided_at: now.toISOString(),
    remind_after: remindAfter(choice, now),
  });
}

/** What the device held when a run started; the status calls that follow can take up to their timeout. */
type Snapshot = { copies: CopySummary[]; decisions: KeepDecision[] };

const sameDecision = (a: KeepDecision, b: KeepDecision) =>
  a.trip_id === b.trip_id && a.server_key === b.server_key && a.server_instance_id === b.server_instance_id && a.decided_at === b.decided_at;

/** A decision stored now for (trip, server key) that the run did not start with: the user answered meanwhile. */
const decidedDuringRun = (snap: Snapshot, now: readonly KeepDecision[], tripId: string, serverKey: string) =>
  now.some((d) => d.trip_id === tripId && d.server_key === serverKey && !snap.decisions.some((s) => sameDecision(s, d)));

/**
 * Store operations for one run, re-checked against the device's state at the moment they act (not the snapshot
 * the plan was made from): a removal happens only if the copy still has the identity the deletion was matched
 * against, and a decision the user saved during the run is never undone or overwritten.
 */
/** The copy is still the one a question was planned from: same package, activation, last check and server identity. */
const sameCopy = (a: CopySummary, b: CopySummary) =>
  a.packageId === b.packageId &&
  a.state === b.state &&
  a.activatedAt === b.activatedAt &&
  a.lastCheckedAt === b.lastCheckedAt &&
  a.apiBaseUrl === b.apiBaseUrl &&
  a.ownerId === b.ownerId &&
  a.serverInstanceId === b.serverInstanceId;

/**
 * `basis` records, per trip, the copy state a question was planned from: the snapshot, or for a re-asked question
 * (the copy changed before a removal) the copy as it was re-read then.
 */
/**
 * The run may still act for the identity it started with: same generation, still `verified`, and the stored row
 * still readable by that identity. Evaluated under the per-trip lock immediately before a removal.
 */
const stillSameIdentity = (ctx: AccessContext) => {
  const now = getAccessContext();
  return now.generation === ctx.generation && now.state === 'verified';
};

function runDeps(snap: Snapshot, current: ServerIdentity, basis: Map<string, CopySummary>, ctx: AccessContext): ApplyDeps {
  const planned = new Map(snap.copies.map((c) => [c.tripId, c]));
  const decisionUnchanged = async (tripId: string, serverKey: string) =>
    !decidedDuringRun(snap, await offlineStore.getDecisions(), tripId, serverKey);
  return {
    removeCopy: async (tripId) => {
      const c = planned.get(tripId);
      if (!c) return 'changed';
      const res = await removeTripIfIdentity(offlineStore, tripId, {
        api_base_url: c.apiBaseUrl,
        owner_id: c.ownerId,
        server_instance_id: c.serverInstanceId,
      }, (row) => stillSameIdentity(ctx) && decideAccess(row, getAccessContext()).allowed);
      return res === 'removed' ? true : res === 'gone' ? false : 'changed';
    },
    reask: async (a) => {
      // Re-plan the copy as it is now against the same answer ("deleted" from the instance the old copy had).
      const instance = planned.get(a.tripId)?.serverInstanceId;
      if (!stillSameIdentity(ctx)) return null;
      const fresh = readableCopies(await listCopies(offlineStore)).filter((c) => c.tripId === a.tripId);
      if (!instance || fresh.length === 0) return null;
      basis.set(a.tripId, fresh[0]);
      const [again] = await planReconcile({
        copies: fresh,
        listedIds: [],
        current,
        statusOf: async () => ({ kind: 'deleted', serverInstanceId: instance, deletedAt: a.deletedAt }),
        decisions: await offlineStore.getDecisions(),
      });
      return again?.type === 'ask' ? again.ask : null;
    },
    clearLegacy: clearSnapshot,
    clearDecision: async (tripId, serverKey) => {
      if (await decisionUnchanged(tripId, serverKey)) await offlineStore.deleteDecision(tripId, serverKey);
    },
    saveDecision: async (d) => {
      // Only ever an update of the decision the plan was made from (adopting an observed instance id): if that
      // decision was deleted (e.g. by a re-download) or replaced during the run, writing would resurrect or
      // overwrite it.
      const mine = (x: KeepDecision) => x.trip_id === d.trip_id && x.server_key === d.server_key;
      const planned = snap.decisions.find(mine);
      const stored = (await offlineStore.getDecisions()).find(mine);
      if (planned && stored && sameDecision(planned, stored)) await offlineStore.putDecision(d);
    },
    now: () => new Date(),
  };
}

/**
 * Questions still worth asking once the run is over: not about a copy that was removed meanwhile, not about one
 * the user chose to keep meanwhile, and not about one that was downloaded or refreshed meanwhile (a different
 * package, activation, last check or server identity than the question was planned from: the server just served
 * it, or the copy is another one). No prompt and no announcement for any of these.
 */
async function stillToAsk(asks: Ask[], snap: Snapshot, basis: ReadonlyMap<string, CopySummary>): Promise<Ask[]> {
  if (asks.length === 0) return asks;
  try {
    const [views, decisions] = await Promise.all([listCopies(offlineStore), offlineStore.getDecisions()]);
    const now = new Map(readableCopies(views).map((c) => [c.tripId, c]));
    return asks.filter((a) => {
      const copy = now.get(a.tripId);
      const was = basis.get(a.tripId);
      if (!copy) return false;
      if (was && !sameCopy(was, copy)) return false;
      return !decidedDuringRun(snap, decisions, a.tripId, a.serverKey);
    });
  } catch {
    return asks; // could not re-read: asking is the safe side (nothing is removed by a question)
  }
}

async function runReconcile(
  ctx: AccessContext,
  copies: CopySummary[],
  decisions: KeepDecision[],
  listedIds: string[],
  statusOf: StatusOf,
  only?: readonly ReconcileAction['type'][],
): Promise<ApplyResult> {
  const snap: Snapshot = { copies, decisions };
  const basis = new Map(copies.map((c) => [c.tripId, c]));
  const current = currentServer(ctx);
  // An authoritative 401/403 locks the session (copies, bookings and keys are kept) and never deletes anything.
  const checked: StatusOf = async (tripId) => {
    const r = await statusOf(tripId);
    if (r.kind === 'unauthorized' && getAccessContext().generation === ctx.generation) void session.reject();
    return r;
  };
  const actions = await planReconcile({ copies, listedIds, current, statusOf: checked, decisions });
  const result = await applyReconcile(actions, runDeps(snap, current, basis, ctx), only);
  if (!stillSameIdentity(ctx)) return { ...result, asks: [] }; // nothing more is said about the previous identity's copies
  return { ...result, asks: await stillToAsk(result.asks, snap, basis) };
}

/** Readable copies for a run, or null when reconciliation must not run (only for a verified identity). */
async function runContext(): Promise<{ ctx: AccessContext; copies: CopySummary[] } | null> {
  const ctx = getAccessContext();
  if (ctx.state !== 'verified' || !ctx.binding) return null;
  // Locked copies are excluded entirely: no status call, no question, no title.
  return { ctx, copies: readableCopies(await listCopies(offlineStore, ctx)) };
}

let latestRun = 0;

/**
 * After a fresh, successful trip list: checks every copy whose trip is not listed with GET /v1/trips/{id}/status
 * and removes it only on a confirmed deletion from the server it came from (offline/reconcile.ts). Everything else
 * is kept and, unless the user already chose to keep it, asked about. Never throws.
 */
export async function reconcileOfflineCopies(listedIds: string[], statusOf: StatusOf = getTripStatus): Promise<ApplyResult | null> {
  const run = ++latestRun;
  try {
    const start = await runContext();
    if (!start) return null;
    const decisions = await offlineStore.getDecisions();
    const result = await runReconcile(start.ctx, start.copies, decisions, listedIds, statusOf);
    if (!stillSameIdentity(start.ctx)) return result; // the screens were torn down; publish nothing
    // A newer run speaks for the questions; an older one still reports what it removed.
    if (run === latestRun) publishOutcome(result);
    else publishOutcome({ asks: [], removed: result.removed, resolved: [] }, new Set(result.removed.map((r) => r.tripId)));
    return result;
  } catch {
    return null;
  }
}

/**
 * The live trip screen got 404 TRIP_NOT_FOUND. That alone deletes nothing: the trip's status is checked and only a
 * confirmed deletion from the copy's own server removes the copy; otherwise the user is asked. Never throws.
 */
export async function reconcileOneCopy(tripId: string, statusOf: StatusOf = getTripStatus): Promise<ApplyResult | null> {
  try {
    const start = await runContext();
    if (!start) return null;
    const copies = start.copies.filter((c) => c.tripId === tripId);
    if (copies.length === 0) return null;
    const decisions = await offlineStore.getDecisions();
    const result = await runReconcile(start.ctx, copies, decisions, [], statusOf, ['remove_confirmed']);
    if (!stillSameIdentity(start.ctx)) return result;
    publishOutcome(result, new Set([tripId]));
    return result;
  } catch {
    return null;
  }
}

/** The trip was just loaded from the current server: a "keep" decision about it no longer applies. */
export async function noteTripOnServer(tripId: string): Promise<void> {
  try {
    await offlineStore.deleteDecision(tripId, serverKeyOf(currentServer()));
  } catch {
    // best effort (also: no verified identity right now): a stale keep decision only means one question fewer
  }
  forgetTrip(tripId);
}

/** "Keep on this device": remembered for this server until the server state changes or the copy goes. */
export async function keepCopy(ask: Ask): Promise<void> {
  await offlineStore.putDecision({
    trip_id: ask.tripId,
    server_key: ask.serverKey,
    server_instance_id: ask.observedInstance,
    decided_at: new Date().toISOString(),
  });
  resolveAsk(ask.tripId);
}

/** "Remove from this device" (after confirmation): the copy, its saved bookings and the legacy snapshot. */
export async function removeCopyAfterAsk(tripId: string): Promise<void> {
  try {
    await removeTripOffline(tripId);
  } finally {
    await clearSnapshot(tripId);
  }
}
