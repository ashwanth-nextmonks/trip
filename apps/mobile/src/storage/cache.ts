import Storage from 'expo-sqlite/kv-store';

import type { Booking, Trip, Version } from '../api/types';

// Offline copy of the last itinerary the user viewed. Contains no location data.
export type TripSnapshot = { trip: Trip; version: Version; bookings: Booking[]; savedAt: string };

const key = (tripId: string) => `trip-snapshot:${tripId}`;

export async function saveSnapshot(snapshot: TripSnapshot): Promise<void> {
  try {
    await Storage.setItem(key(snapshot.trip.id), JSON.stringify(snapshot));
  } catch {
    // Cache is best-effort; a failed write must never block the live view.
  }
}

export async function loadSnapshot(tripId: string): Promise<TripSnapshot | null> {
  try {
    const raw = await Storage.getItem(key(tripId));
    return raw ? (JSON.parse(raw) as TripSnapshot) : null;
  } catch {
    return null;
  }
}

export async function clearSnapshot(tripId: string): Promise<void> {
  try {
    await Storage.removeItem(key(tripId));
  } catch {
    // ignore
  }
}
