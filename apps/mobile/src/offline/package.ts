import { API_URL, ApiError, DEV_USER, api } from '../api/client';
import { IntegrityError, KeyMissingError, destroyAllKeys, destroyKey, open, seal, sha256Hex, utf8Length } from './crypto';
import {
  PACKAGE_FORMAT,
  PART_NAMES,
  type BookingsPart,
  type CopyIdentity,
  type ItineraryPart,
  type Manifest,
  type OfflineTrip,
  type PackageRow,
  type PackageStore,
  type PartName,
  type PlacesPart,
} from './types';

/**
 * Room kept free beyond the package itself. Android's reported available space includes a system reserve that apps
 * cannot write into (measured on the Android 17 emulator: 182 MB reported while ~30 MB was writable), so the margin
 * covers that reserve plus headroom. Write-time "disk full" errors are still caught (see `write`).
 */
export const STORAGE_RESERVE_BYTES = 200 * 1024 * 1024;
/** After this long without a successful refresh the copy is called out as possibly out of date. */
export const STALE_AFTER_MS = 24 * 3600 * 1000;
/** Device copies are removed this long after the trip's last day (same rule as docs/PRIVACY.md). */
export const RETAIN_AFTER_TRIP_DAYS = 30;

export type DownloadCode =
  | 'INVALID_MANIFEST'
  | 'INSUFFICIENT_STORAGE'
  | 'CHECKSUM_MISMATCH'
  | 'PACKAGE_CHANGED'
  | 'INTEGRITY_FAILED'
  | 'CANCELLED'
  | 'BUSY';

export class OfflinePackageError extends Error {
  constructor(public code: DownloadCode, message: string) {
    super(message);
  }
}

/** The server this app is talking to right now: API base URL and owner (the development user until real auth). */
export type ServerIdentity = { apiBaseUrl: string; ownerId: string };

/** Trailing slashes do not make a different server. */
export const normalizeBaseUrl = (url: string) => url.replace(/\/+$/, '');

export const currentServer = (): ServerIdentity => ({ apiBaseUrl: normalizeBaseUrl(API_URL), ownerId: DEV_USER });

export type Io = {
  getManifest: (tripId: string) => Promise<Manifest>;
  getPart: (tripId: string, packageId: string, name: PartName) => Promise<string>;
  freeBytes: () => Promise<number | null>;
  now: () => Date;
  /** Recorded on the copy at activation, so a later "deleted" answer can be matched to the server it came from. */
  server: () => ServerIdentity;
};

export const defaultIo = (freeBytes: () => Promise<number | null>): Io => ({
  getManifest: (tripId) => api.get<Manifest>(`/v1/trips/${tripId}/offline-package`),
  getPart: (tripId, packageId, name) =>
    api.getText(`/v1/trips/${tripId}/offline-package/parts/${name}?package_id=${encodeURIComponent(packageId)}`),
  freeBytes,
  now: () => new Date(),
  server: currentServer,
});

const HEX64 = /^[0-9a-f]{64}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const DISK_FULL = /SQLITE_FULL|disk is full|database or disk is full|ENOSPC|no space left/i;

function storageError(): OfflinePackageError {
  return new OfflinePackageError(
    'INSUFFICIENT_STORAGE',
    'Not enough free space on this device to save the new copy. Your existing offline copy, if any, was kept.',
  );
}

/** Runs a store write; a full disk becomes INSUFFICIENT_STORAGE whichever layer notices it first. */
async function write<T>(op: () => Promise<T>): Promise<T> {
  try {
    return await op();
  } catch (e) {
    if (DISK_FULL.test(e instanceof Error ? e.message : String(e))) throw storageError();
    throw e;
  }
}

/** One operation (download or removal) per trip at a time: a removal can never race a download into orphans. */
const inFlight = new Map<string, Promise<unknown>>();

async function exclusive<T>(tripId: string, op: () => Promise<T>): Promise<T> {
  if (inFlight.has(tripId)) throw new OfflinePackageError('BUSY', 'An offline-copy operation for this trip is already running.');
  const p = op();
  inFlight.set(tripId, p);
  try {
    return await p;
  } finally {
    inFlight.delete(tripId);
  }
}

export function validateManifest(m: unknown, tripId: string): Manifest {
  const x = m as Manifest;
  const ok =
    !!x &&
    x.format === PACKAGE_FORMAT &&
    x.trip_id === tripId &&
    HEX64.test(x.package_id) &&
    DATE.test(x.trip_end_date ?? '') &&
    Number.isSafeInteger(x.total_bytes) &&
    x.total_bytes >= 0 &&
    Array.isArray(x.parts) &&
    x.parts.length === PART_NAMES.length &&
    PART_NAMES.every((n) => x.parts.some((p) => p.name === n && HEX64.test(p.sha256) && Number.isSafeInteger(p.bytes) && p.bytes >= 0)) &&
    x.contains_live_conditions === false;
  if (!ok) throw new OfflinePackageError('INVALID_MANIFEST', 'The server sent an offline package this app cannot read.');
  return x;
}

/** The manifest's server instance id, or null when absent or not a usable id (null = unknown, never a match). */
export function manifestInstance(m: Pick<Manifest, 'server_instance_id'>): string | null {
  const id = m.server_instance_id;
  return typeof id === 'string' && id.trim() !== '' ? id : null;
}

/** True only for failures that prove the stored data unreadable; transient errors are not "damage". */
const definitive = (e: unknown) => e instanceof KeyMissingError || e instanceof IntegrityError || e instanceof SyntaxError;

/** null when the manifest is definitively unreadable; transient failures propagate. */
async function openManifest(row: PackageRow): Promise<Manifest | null> {
  try {
    return JSON.parse(await open(row.trip_id, row.package_id, 'manifest', row.manifest_sealed)) as Manifest;
  } catch (e) {
    if (definitive(e)) return null;
    throw e;
  }
}

/** Decrypt and re-hash a stored part; null when missing, unreadable or altered. Transient failures propagate. */
async function verifyPart(row: PackageRow, manifest: Manifest, name: PartName, payload: string | null | undefined): Promise<string | null> {
  const entry = manifest.parts.find((p) => p.name === name);
  if (!entry || payload == null) return null;
  let text: string;
  try {
    text = await open(row.trip_id, row.package_id, name, payload);
  } catch (e) {
    if (definitive(e)) return null;
    throw e;
  }
  return (await sha256Hex(text)) === entry.sha256 ? text : null;
}

/** True when the active copy can be fully decrypted and verified (used before declaring it "up to date"). */
async function activeIsReadable(store: PackageStore, tripId: string): Promise<boolean> {
  const active = await store.readActive(tripId);
  if (!active) return false;
  const manifest = await openManifest(active.row);
  if (!manifest) return false;
  for (const name of PART_NAMES) if ((await verifyPart(active.row, manifest, name, active.parts[name])) === null) return false;
  return true;
}

export type Progress = { done: number; total: number; resumed: number };
export type DownloadResult = { status: 'up_to_date' | 'activated'; packageId: string; resumed: number; repaired: boolean };

async function downloadOnce(store: PackageStore, io: Io, tripId: string, onProgress?: (p: Progress) => void): Promise<DownloadResult> {
  const manifest = validateManifest(await io.getManifest(tripId), tripId);
  let rows = await store.getPackages(tripId);
  let repaired = false;
  const active = rows.find((r) => r.state === 'active');
  const nowIso = () => io.now().toISOString();
  if (active && !(await activeIsReadable(store, tripId))) {
    // Unreadable (key lost, e.g. after a backup restore, or data damaged): purge it and download afresh.
    await purgeTrip(store, tripId);
    rows = [];
    repaired = true;
  } else if (active?.package_id === manifest.package_id) {
    await store.touch(tripId, active.package_id, nowIso());
    // The old sealed manifest is kept here. If the copy was saved from this same URL and owner but without an
    // instance id (older server), record the one this server just sent with the identical package.
    const instance = manifestInstance(manifest);
    if (instance) {
      const { apiBaseUrl, ownerId } = io.server();
      await store.backfillInstance(tripId, active.package_id, instance, normalizeBaseUrl(apiBaseUrl), ownerId);
    }
    await store.deleteDecision(tripId); // the server just served this trip: an earlier "keep" no longer applies
    return { status: 'up_to_date', packageId: manifest.package_id, resumed: 0, repaired };
  }
  // An interrupted download of different (older) content can never be completed: drop it.
  for (const r of rows) {
    if (r.state === 'staging' && r.package_id !== manifest.package_id) await store.deletePackage(tripId, r.package_id);
  }
  const free = await io.freeBytes();
  // Sealed base64 is ~1.4x; staging and the old active package coexist until activation.
  const needed = Math.ceil(manifest.total_bytes * 2) + STORAGE_RESERVE_BYTES;
  if (free !== null && free < needed) {
    throw new OfflinePackageError(
      'INSUFFICIENT_STORAGE',
      `Not enough free space: about ${Math.ceil(needed / 1048576)} MB needed, ${Math.floor(free / 1048576)} MB reported free. ` +
        'Your existing offline copy, if any, was kept.',
    );
  }
  let staged = rows.find((r) => r.state === 'staging' && r.package_id === manifest.package_id);
  if (staged && !(await openManifest(staged))) {
    await store.deletePackage(tripId, staged.package_id); // unreadable staging (key lost): restart it
    staged = undefined;
  }
  if (!staged) {
    const sealedManifest = await seal(tripId, manifest.package_id, 'manifest', JSON.stringify(manifest));
    await write(() => store.putStaging({ trip_id: tripId, package_id: manifest.package_id, manifest_sealed: sealedManifest, trip_end_date: manifest.trip_end_date }));
    staged = (await store.getPackages(tripId)).find((r) => r.package_id === manifest.package_id)!;
  }
  let resumed = 0;
  let done = 0;
  for (const entry of manifest.parts) {
    if ((await verifyPart(staged, manifest, entry.name, await store.getPart(tripId, manifest.package_id, entry.name))) !== null) {
      resumed += 1;
    } else {
      let text: string;
      try {
        text = await io.getPart(tripId, manifest.package_id, entry.name);
      } catch (e) {
        if (e instanceof ApiError && e.code === 'PACKAGE_CHANGED') {
          await store.deletePackage(tripId, manifest.package_id);
          throw new OfflinePackageError('PACKAGE_CHANGED', 'The trip changed during the download. Please try again.');
        }
        throw e; // offline or server error: verified parts stay staged for the next attempt
      }
      if ((await sha256Hex(text)) !== entry.sha256 || utf8Length(text) !== entry.bytes) {
        throw new OfflinePackageError('CHECKSUM_MISMATCH', `Part "${entry.name}" failed its checksum and was discarded.`);
      }
      const sealed = await seal(tripId, manifest.package_id, entry.name, text);
      if (!(await write(() => store.putPart(tripId, manifest.package_id, entry.name, sealed)))) {
        throw new OfflinePackageError('CANCELLED', 'The download stopped because the offline copy was removed.');
      }
    }
    done += 1;
    onProgress?.({ done, total: manifest.parts.length, resumed });
  }
  for (const entry of manifest.parts) {
    if ((await verifyPart(staged, manifest, entry.name, await store.getPart(tripId, manifest.package_id, entry.name))) === null) {
      throw new OfflinePackageError('INTEGRITY_FAILED', `Part "${entry.name}" could not be verified after saving.`);
    }
  }
  const { apiBaseUrl, ownerId } = io.server();
  await write(() =>
    store.activate(tripId, manifest.package_id, nowIso(), {
      api_base_url: normalizeBaseUrl(apiBaseUrl),
      owner_id: ownerId,
      server_instance_id: manifestInstance(manifest),
    }),
  );
  await store.deleteDecision(tripId); // re-downloaded: any earlier "keep" decision is cleared
  return { status: 'activated', packageId: manifest.package_id, resumed, repaired };
}

/**
 * Download → verify → activate. The working package is never touched until the new one is complete and verified,
 * and activation is a single atomic store operation. Verified parts of an interrupted download are reused. The
 * server's package can change between the manifest and a part (e.g. a fact expiring); one automatic restart is made.
 */
export function downloadPackage(store: PackageStore, io: Io, tripId: string, onProgress?: (p: Progress) => void): Promise<DownloadResult> {
  return exclusive(tripId, async () => {
    try {
      return await downloadOnce(store, io, tripId, onProgress);
    } catch (e) {
      if (e instanceof OfflinePackageError && e.code === 'PACKAGE_CHANGED') return downloadOnce(store, io, tripId, onProgress);
      throw e;
    }
  });
}

async function purgeTrip(store: PackageStore, tripId: string): Promise<void> {
  try {
    await store.deleteTrip(tripId);
  } finally {
    await destroyKey(tripId); // crypto-shred whatever might remain in free pages
  }
}

/** Removes one trip's offline data and destroys its key. Serialised with downloads of that trip. */
export function removeTrip(store: PackageStore, tripId: string): Promise<void> {
  return exclusive(tripId, () => purgeTrip(store, tripId));
}

/**
 * Removes one trip's offline data only if its stored copy still has exactly `expected` server identity, checked
 * under the same per-trip lock as downloads (so a re-download cannot slip in between the check and the removal).
 * 'gone': nothing stored any more; 'changed': kept, because the copy now records another (or no) identity.
 */
export function removeTripIfIdentity(store: PackageStore, tripId: string, expected: CopyIdentity): Promise<'removed' | 'gone' | 'changed'> {
  return exclusive(tripId, async () => {
    const rows = await store.getPackages(tripId);
    if (rows.length === 0) return 'gone';
    const row = rows.find((r) => r.state === 'active');
    const same =
      row !== undefined &&
      row.api_base_url === expected.api_base_url &&
      row.owner_id === expected.owner_id &&
      row.server_instance_id === expected.server_instance_id;
    if (!same) return 'changed';
    await purgeTrip(store, tripId);
    return 'removed';
  });
}

/** Removes every offline copy and destroys every key, even if the database cleanup fails part-way. */
export async function removeAll(store: PackageStore): Promise<void> {
  if (inFlight.size > 0) throw new OfflinePackageError('BUSY', 'An offline download is running; try again when it finishes.');
  let ids: string[] = [];
  try {
    ids = [...new Set((await store.listAll()).map((r) => r.trip_id))];
    await store.deleteAll();
  } finally {
    await destroyAllKeys(ids);
  }
}

export type CopySummary = {
  tripId: string;
  state: 'ok' | 'damaged' | 'interrupted';
  /** The package row summarised (the active one, else an unfinished download). */
  packageId: string;
  title: string | null;
  /** From the copy itself (sealed manifest); null when it cannot be read. */
  startDate: string | null;
  endDate: string | null;
  /** Where the copy was downloaded from; null = unknown (copies saved before this was recorded, or not finished). */
  apiBaseUrl: string | null;
  ownerId: string | null;
  serverInstanceId: string | null;
  versionId: string | null;
  versionNumber: number | null;
  totalBytes: number | null;
  activatedAt: string | null;
  lastCheckedAt: string | null;
};

/** What is on this device, per trip (decrypts only the manifests). */
export async function listCopies(store: PackageStore): Promise<CopySummary[]> {
  const byTrip = new Map<string, PackageRow[]>();
  for (const r of await store.listAll()) byTrip.set(r.trip_id, [...(byTrip.get(r.trip_id) ?? []), r]);
  const out: CopySummary[] = [];
  for (const [tripId, rows] of byTrip) {
    const active = rows.find((r) => r.state === 'active');
    const row = active ?? rows[0];
    const m = await openManifest(row);
    out.push({
      tripId,
      state: !active ? 'interrupted' : m ? 'ok' : 'damaged',
      packageId: row.package_id,
      title: m?.title ?? null,
      startDate: m?.trip_start_date ?? null,
      endDate: m?.trip_end_date ?? null,
      apiBaseUrl: row.api_base_url ?? null,
      ownerId: row.owner_id ?? null,
      serverInstanceId: row.server_instance_id ?? null,
      versionId: m?.version_id ?? null,
      versionNumber: m?.version_number ?? null,
      totalBytes: m?.total_bytes ?? null,
      activatedAt: active?.activated_at ?? null,
      lastCheckedAt: active?.last_checked_at ?? null,
    });
  }
  return out.sort((a, b) => (b.activatedAt ?? '').localeCompare(a.activatedAt ?? ''));
}

export async function copyFor(store: PackageStore, tripId: string): Promise<CopySummary | null> {
  return (await listCopies(store)).find((c) => c.tripId === tripId) ?? null;
}

export type LoadResult =
  | { status: 'none' }
  | { status: 'corrupt' }
  | { status: 'error'; message: string }
  | { status: 'ok'; trip: OfflineTrip };

/** Reads the active package for display. Any failed check returns `corrupt`: partial data is never shown. */
export async function loadOfflineTrip(store: PackageStore, tripId: string): Promise<LoadResult> {
  // Any failure that does not PROVE the copy unreadable (database busy, keystore unavailable…) is reported as an
  // error to retry; only definitive failures are "corrupt". Nothing here ever deletes data.
  let active;
  let manifest: Manifest | null;
  const texts: Partial<Record<PartName, string>> = {};
  try {
    active = await store.readActive(tripId);
    if (!active) return { status: 'none' };
    manifest = await openManifest(active.row);
    if (!manifest) return { status: 'corrupt' };
    for (const name of PART_NAMES) {
      const text = await verifyPart(active.row, manifest, name, active.parts[name]);
      if (text === null) return { status: 'corrupt' };
      texts[name] = text;
    }
  } catch (e) {
    return { status: 'error', message: e instanceof Error ? e.message : String(e) };
  }
  return {
    status: 'ok',
    trip: {
      manifest,
      itinerary: JSON.parse(texts.itinerary!) as ItineraryPart,
      places: JSON.parse(texts.places!) as PlacesPart,
      bookings: JSON.parse(texts.bookings!) as BookingsPart,
      activatedAt: active.row.activated_at!,
      lastCheckedAt: active.row.last_checked_at,
    },
  };
}

/**
 * Startup housekeeping:
 * - removes copies 30 days after the trip's last day (readable without decrypting);
 * - removes parts left without a package row.
 * It deliberately takes no server data: what the server lists (or fails to list) never removes a copy. Only a
 * confirmed deletion does, via offline/reconcile.ts.
 */
export async function sweep(store: PackageStore, now: Date): Promise<string[]> {
  const removed: string[] = [];
  const tripIds = [...new Set((await store.listAll()).map((r) => r.trip_id))];
  for (const tripId of tripIds) {
    const rows = await store.getPackages(tripId);
    const end = rows[0]?.trip_end_date;
    const expired = end ? now.getTime() > new Date(`${end}T00:00:00Z`).getTime() + (RETAIN_AFTER_TRIP_DAYS + 1) * 86_400_000 : false;
    if (expired) {
      if (inFlight.has(tripId)) continue;
      await removeTrip(store, tripId);
      removed.push(tripId);
    }
  }
  await store.deleteOrphans();
  return removed;
}

/** Freshness of the device copy itself (when it was last confirmed against the server). */
export function copyAge(trip: Pick<OfflineTrip, 'activatedAt' | 'lastCheckedAt'>, now: Date): { since: string; stale: boolean } {
  const since = trip.lastCheckedAt && trip.lastCheckedAt > trip.activatedAt ? trip.lastCheckedAt : trip.activatedAt;
  return { since, stale: now.getTime() - new Date(since).getTime() > STALE_AFTER_MS };
}

/** A packaged fact is shown only while its source-backed expiry has not passed *now*; no expiry means unknown. */
export function factIsCurrent(f: { value_status: string; expires_at: string | null }, now: Date): boolean {
  return f.value_status === 'known' && f.expires_at !== null && new Date(f.expires_at).getTime() > now.getTime();
}

// Keys whose values describe changeable conditions; shown with an explicit "not live" note (mirrors the server's
// 7-day curation policy keys).
const VOLATILE = ['access', 'closure', 'closed', 'permit', 'hazard', 'safety', 'trail', 'road', 'hours', 'status', 'difficulty', 'guide', 'fee', 'open'];
export const isVolatileFact = (key: string) => VOLATILE.some((p) => key.includes(p));

export { KeyMissingError };
