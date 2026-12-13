import Storage from 'expo-sqlite/kv-store';

import type { Booking, Trip, Version } from '../api/types';

// RETIRED legacy snapshot of the last itinerary the user viewed (itinerary text and fixed times only — no traveler
// profiles and no location), stored unencrypted by earlier builds. It is no longer written; app start wipes it
// (startupHousekeeping). It is also removed on trip/account deletion and on a confirmed server deletion of the trip
// (offline/reconcile.ts; never on a 404 or a missing list entry). The 30-day expiry below applies ONLY to this
// retired, unencrypted snapshot. It is NOT the user's offline download: offline copies (src/offline) are never
// removed because of a trip's age.
export type TripSnapshot = { trip: Trip; version: Version; bookings: Booking[]; savedAt: string };

const INDEX = 'trip-snapshot-index';
const RETAIN_AFTER_TRIP_DAYS = 30;
const key = (tripId: string) => `trip-snapshot:${tripId}`;

async function readIndex(): Promise<string[]> {
  try {
    const raw = await Storage.getItem(INDEX);
    return raw ? (JSON.parse(raw) as string[]) : [];
  } catch {
    return [];
  }
}

async function writeIndex(ids: string[]): Promise<void> {
  await Storage.setItem(INDEX, JSON.stringify([...new Set(ids)]));
}

export function isExpired(snapshot: TripSnapshot, now: Date = new Date()): boolean {
  const end = new Date(`${snapshot.trip.end_date}T00:00:00Z`).getTime();
  return now.getTime() > end + (RETAIN_AFTER_TRIP_DAYS + 1) * 86_400_000;
}

export async function saveSnapshot(snapshot: TripSnapshot, now: Date = new Date()): Promise<void> {
  if (isExpired(snapshot, now)) return; // past the retention window: never (re)store
  try {
    await Storage.setItem(key(snapshot.trip.id), JSON.stringify(snapshot));
    await writeIndex([...(await readIndex()), snapshot.trip.id]);
  } catch {
    // Cache is best-effort; a failed write must never block the live view.
  }
}

export async function loadSnapshot(tripId: string, now: Date = new Date()): Promise<TripSnapshot | null> {
  try {
    const raw = await Storage.getItem(key(tripId));
    if (!raw) return null;
    const snapshot = JSON.parse(raw) as TripSnapshot;
    if (isExpired(snapshot, now)) {
      await clearSnapshot(tripId);
      return null;
    }
    return snapshot;
  } catch {
    return null;
  }
}

export async function clearSnapshot(tripId: string): Promise<void> {
  try {
    await Storage.removeItem(key(tripId));
    await writeIndex((await readIndex()).filter((id) => id !== tripId));
  } catch {
    // ignore
  }
}

export async function clearAllSnapshots(): Promise<void> {
  for (const id of await readIndex()) {
    try {
      await Storage.removeItem(key(id));
    } catch {
      // continue clearing the rest
    }
  }
  try {
    await Storage.removeItem(INDEX);
  } catch {
    // ignore
  }
}

/** Run at app start: removes every device copy past its retention window, opened or not. */
export async function sweepExpiredSnapshots(now: Date = new Date()): Promise<void> {
  for (const id of await readIndex()) await loadSnapshot(id, now);
}
