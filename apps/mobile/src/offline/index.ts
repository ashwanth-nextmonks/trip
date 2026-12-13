import { Paths } from 'expo-file-system';

import { getTripStatus } from '../api/client';
import { clearAllSnapshots, clearSnapshot } from '../storage/cache';
import { currentServer, defaultIo, downloadPackage, listCopies, removeAll, removeTrip, sweep, type Progress } from './package';
import { clearAllPrompts, forgetTrip, publishOutcome, resolveAsk } from './prompts';
import { applyReconcile, planReconcile, serverKeyOf, type ApplyDeps, type ApplyResult, type Ask, type StatusOf } from './reconcile';
import { sqliteStore } from './sqliteStore';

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

/** Removes one trip's copy, saved bookings, key and keep decisions from this device. */
export const removeTripOffline = async (tripId: string): Promise<void> => {
  await removeTrip(offlineStore, tripId);
  resolveAsk(tripId);
};

/** Removes every offline copy (and keep decision) from this device and destroys every key. Works offline. */
export const removeAllOfflineData = async (): Promise<void> => {
  try {
    await removeAll(offlineStore);
  } finally {
    clearAllPrompts();
  }
};

/**
 * Run at app start. Applies the retention rule to offline copies, removes orphaned parts, and retires the legacy
 * automatic snapshots (an unencrypted copy written without the user asking; replaced by the user-controlled,
 * encrypted offline package).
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

const applyDeps = (): ApplyDeps => ({
  removeCopy: async (tripId) => {
    if ((await offlineStore.getPackages(tripId)).length === 0) return false;
    await removeTrip(offlineStore, tripId);
    return true;
  },
  clearLegacy: clearSnapshot,
  clearDecision: (tripId, serverKey) => offlineStore.deleteDecision(tripId, serverKey),
  saveDecision: (d) => offlineStore.putDecision(d),
  now: () => new Date(),
});

let latestRun = 0;

/**
 * After a fresh, successful trip list: checks every copy whose trip is not listed with GET /v1/trips/{id}/status
 * and removes it only on a confirmed deletion from the server it came from (offline/reconcile.ts). Everything else
 * is kept and, unless the user already chose to keep it, asked about. Never throws.
 */
export async function reconcileOfflineCopies(listedIds: string[], statusOf: StatusOf = getTripStatus): Promise<ApplyResult | null> {
  const run = ++latestRun;
  try {
    const [copies, decisions] = await Promise.all([listCopies(offlineStore), offlineStore.getDecisions()]);
    const actions = await planReconcile({ copies, listedIds, current: currentServer(), statusOf, decisions });
    const result = await applyReconcile(actions, applyDeps());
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
    const copies = (await listCopies(offlineStore)).filter((c) => c.tripId === tripId);
    if (copies.length === 0) return null;
    const decisions = await offlineStore.getDecisions();
    const actions = await planReconcile({ copies, listedIds: [], current: currentServer(), statusOf, decisions });
    const result = await applyReconcile(actions, applyDeps(), ['remove_confirmed']);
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
    // best effort: a stale keep decision only means one question fewer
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
