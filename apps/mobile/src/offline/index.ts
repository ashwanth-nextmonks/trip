import { Paths } from 'expo-file-system';

import { clearAllSnapshots } from '../storage/cache';
import { defaultIo, downloadPackage, removeAll, removeTrip, sweep, type Progress } from './package';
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
  downloadPackage(offlineStore, defaultIo(freeBytes), tripId, onProgress);

export const removeTripOffline = (tripId: string) => removeTrip(offlineStore, tripId);

/** Removes every offline copy from this device and destroys every key. Works with or without a connection. */
export const removeAllOfflineData = () => removeAll(offlineStore);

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

/** After a successful online trip list: drop copies of trips that no longer exist on the server. */
export async function reconcileWithServer(serverTripIds: string[], now: Date = new Date()): Promise<string[]> {
  try {
    return await sweep(offlineStore, now, serverTripIds);
  } catch {
    return [];
  }
}
