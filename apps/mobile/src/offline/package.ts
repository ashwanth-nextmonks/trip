import { ApiError, OfflineError, api, isAuthRejection } from '../api/client';
import { getAccessContext, normalizeBaseUrl, session, type AccessContext } from '../auth/session';
import { bindingIdentity, decideAccess } from './access';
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
// There is deliberately no age-based deletion: a trip's age never removes its copy or key (WP-OFFLINE-GAPS slice 7).
// Old copies only get a storage recommendation (offline/retention.ts).

export type DownloadCode =
  | 'INVALID_MANIFEST'
  | 'INSUFFICIENT_STORAGE'
  | 'CHECKSUM_MISMATCH'
  | 'PACKAGE_CHANGED'
  | 'INTEGRITY_FAILED'
  | 'CANCELLED'
  | 'BUSY'
  /** No verified identity, or the stored copy belongs to another identity: nothing was read or changed. */
  | 'LOCKED';

export class OfflinePackageError extends Error {
  constructor(public code: DownloadCode, message: string) {
    super(message);
  }
}

/**
 * The server identity this app is verified against: API base URL, owner id and server instance id, all from the
 * server's GET /v1/session answer (src/auth/session.ts). The instance is optional only for the pure planner's inputs.
 */
export type ServerIdentity = { apiBaseUrl: string; ownerId: string; serverInstanceId?: string | null };

export { normalizeBaseUrl };

export const lockedError = (message = 'Sign in to use offline copies on this device.') => new OfflinePackageError('LOCKED', message);

/** The verified binding as a ServerIdentity; throws LOCKED unless the session is verified right now. */
export function currentServer(ctx: AccessContext = getAccessContext()): ServerIdentity {
  const id = bindingIdentity(ctx);
  if (ctx.state !== 'verified' || !id) throw lockedError();
  return { apiBaseUrl: id.api_base_url!, ownerId: id.owner_id!, serverInstanceId: id.server_instance_id };
}

export type Io = {
  getManifest: (tripId: string) => Promise<Manifest>;
  getPart: (tripId: string, packageId: string, name: PartName) => Promise<string>;
  freeBytes: () => Promise<number | null>;
  now: () => Date;
  /**
   * The verified identity the copy is recorded with (staging and activation), so only that identity can read it and
   * a later "deleted" answer can be matched to the server it came from. Throws LOCKED when there is none.
   */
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

/** True while any offline download, removal or recovery is running (review L-d: account erasure waits for it). */
export const offlineWorkRunning = (): boolean => inFlight.size > 0;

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

/** All three identity fields known and equal (a NULL never matches). */
function sameIdentity(row: CopyIdentity, id: CopyIdentity): boolean {
  return (
    row.api_base_url !== null &&
    row.owner_id !== null &&
    row.server_instance_id !== null &&
    row.api_base_url === id.api_base_url &&
    row.owner_id === id.owner_id &&
    row.server_instance_id === id.server_instance_id
  );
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
  // Authorization first: nothing is fetched, decrypted or written without a verified identity.
  const start = getAccessContext();
  if (start.state !== 'verified') throw lockedError();
  const server = io.server();
  // The identity the copy will be recorded with must be exactly the session's verified binding (review LOW).
  const bound = bindingIdentity(start);
  if (
    !bound ||
    normalizeBaseUrl(server.apiBaseUrl) !== bound.api_base_url ||
    server.ownerId !== bound.owner_id ||
    (server.serverInstanceId ?? null) !== bound.server_instance_id
  ) {
    throw lockedError();
  }
  const sameSignIn = () => {
    if (getAccessContext().generation !== start.generation) {
      throw lockedError('The sign-in changed during the download. Parts already checked were kept.');
    }
  };
  /** The requests sent now carry the credential the binding was verified with (review H1, defence in depth). */
  const sameCredential = async () => {
    if (!(await session.credentialIsVerified())) throw lockedError();
    sameSignIn();
  };
  if (session.credentialIsVerifiedNow() === false) throw lockedError();
  const manifest = validateManifest(await io.getManifest(tripId), tripId);
  // The answer may arrive after a sign-out or account switch: re-check before any store read, decrypt or write.
  await sameCredential();
  const sent = manifestInstance(manifest);
  const verifiedInstance = server.serverInstanceId ?? null;
  if (sent && verifiedInstance && sent !== verifiedInstance) {
    throw lockedError('The server’s data changed since your sign-in was checked. Sign in again, then retry.');
  }
  const identity: CopyIdentity = {
    api_base_url: normalizeBaseUrl(server.apiBaseUrl),
    owner_id: server.ownerId,
    server_instance_id: verifiedInstance ?? sent,
  };
  let rows = await store.getPackages(tripId);
  // Any stored row (copy or unfinished download) of another or unknown identity: refuse WITHOUT reading it. It is
  // neither decrypted nor overwritten (legacy recovery is a later slice; the user can remove it after confirming).
  if (rows.some((r) => !sameIdentity(r, identity))) {
    throw lockedError('This device holds an offline copy of this trip saved by a different sign-in or server. Remove it first.');
  }
  let repaired = false;
  const active = rows.find((r) => r.state === 'active');
  const nowIso = () => io.now().toISOString();
  sameSignIn(); // before decrypting the active copy
  if (active && !(await activeIsReadable(store, tripId))) {
    await sameCredential(); // review L-R3-4: before purging anything
    // Unreadable (key lost, e.g. after a backup restore, or data damaged): purge it and download afresh.
    await purgeTrip(store, tripId);
    rows = [];
    repaired = true;
  } else if (active?.package_id === manifest.package_id) {
    sameSignIn();
    // The old sealed manifest is kept. No instance backfill any more: a copy with an unknown identity is locked and
    // never reaches this point (it is never adopted by the current account).
    await store.touch(tripId, active.package_id, nowIso());
    await sameCredential(); // review L-e: before deleting anything
    await store.deleteDecision(tripId); // the server just served this trip: an earlier "keep" no longer applies
    return { status: 'up_to_date', packageId: manifest.package_id, resumed: 0, repaired };
  }
  // An interrupted download of different (older) content can never be completed: drop it.
  await sameCredential(); // review L-R3-4: before deleting anything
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
  sameSignIn(); // before decrypting an unfinished download
  if (staged && !(await openManifest(staged))) {
    await sameCredential(); // review L-R3-4: before deleting anything
    await store.deletePackage(tripId, staged.package_id); // unreadable staging (key lost): restart it
    staged = undefined;
  }
  if (!staged) {
    sameSignIn(); // before the first write of this download
    const sealedManifest = await seal(tripId, manifest.package_id, 'manifest', JSON.stringify(manifest));
    await write(() =>
      store.putStaging({ trip_id: tripId, package_id: manifest.package_id, manifest_sealed: sealedManifest, ...identity }),
    );
    staged = (await store.getPackages(tripId)).find((r) => r.package_id === manifest.package_id)!;
  }
  let resumed = 0;
  let done = 0;
  for (const entry of manifest.parts) {
    sameSignIn();
    if ((await verifyPart(staged, manifest, entry.name, await store.getPart(tripId, manifest.package_id, entry.name))) !== null) {
      resumed += 1;
    } else {
      let text: string;
      try {
        text = await io.getPart(tripId, manifest.package_id, entry.name);
      } catch (e) {
        if (e instanceof ApiError && e.code === 'PACKAGE_CHANGED') {
          await sameCredential(); // review L-e: the answer may speak for another sign-in; delete nothing then
          await store.deletePackage(tripId, manifest.package_id);
          throw new OfflinePackageError('PACKAGE_CHANGED', 'The trip changed during the download. Please try again.');
        }
        throw e; // offline or server error: verified parts stay staged for the next attempt
      }
      await sameCredential(); // review L-e: the part was fetched as the verified credential, before sealing it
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
  await sameCredential(); // review L-e: before decrypting the staged parts again
  for (const entry of manifest.parts) {
    sameSignIn();
    if ((await verifyPart(staged, manifest, entry.name, await store.getPart(tripId, manifest.package_id, entry.name))) === null) {
      throw new OfflinePackageError('INTEGRITY_FAILED', `Part "${entry.name}" could not be verified after saving.`);
    }
  }
  await sameCredential();
  await write(() => store.activate(tripId, manifest.package_id, nowIso(), identity));
  await store.deleteDecision(tripId); // re-downloaded: any earlier "keep" decision is cleared
  await store.deleteRetentionChoice(tripId); // new package: a storage choice made for the old one no longer applies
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
export function removeTripIfIdentity(
  store: PackageStore,
  tripId: string,
  expected: CopyIdentity,
  /** Evaluated under the lock immediately before the removal; false keeps the copy ('changed'). */
  guard?: (row: PackageRow) => boolean,
): Promise<'removed' | 'gone' | 'changed'> {
  return exclusive(tripId, async () => {
    const rows = await store.getPackages(tripId);
    if (rows.length === 0) return 'gone';
    const row = rows.find((r) => r.state === 'active');
    const same =
      row !== undefined &&
      row.api_base_url === expected.api_base_url &&
      row.owner_id === expected.owner_id &&
      row.server_instance_id === expected.server_instance_id;
    if (!same || (guard && !guard(row))) return 'changed';
    await purgeTrip(store, tripId);
    return 'removed';
  });
}

/**
 * Removes one trip's offline data only if, under the per-trip lock immediately before the purge, every stored row of
 * it is readable by the live session and the generation is still `ctx`'s. Used for account erasure: copies of other
 * identities (locked) are never touched. 'kept': not readable now (or the sign-in changed); nothing was removed.
 */
export function removeTripIfReadable(store: PackageStore, tripId: string, ctx: AccessContext): Promise<'removed' | 'gone' | 'kept'> {
  return exclusive(tripId, async () => {
    const rows = await store.getPackages(tripId);
    if (rows.length === 0) return 'gone';
    const live = getAccessContext();
    if (live.generation !== ctx.generation || !rows.every((r) => decideAccess(r, live).allowed)) return 'kept';
    await purgeTrip(store, tripId);
    return 'removed';
  });
}

/**
 * One trip's stored copy as it was when an account erasure started (privacy review M3): the package ids of all its
 * rows and the identity they are bound to (all three fields known; every row had exactly this identity).
 */
export type StoredCopyRecord = {
  tripId: string;
  /** Sorted package ids of every stored row of the trip (active and unfinished downloads). */
  packageIds: string[];
  identity: { api_base_url: string; owner_id: string; server_instance_id: string };
};

/**
 * The trips every stored row of which `ctx` may read (the same predicate as `listCopies`' readable views), recorded
 * by stored identity. Reads only the plaintext row columns: nothing is decrypted.
 */
export async function recordReadableRows(store: PackageStore, ctx: AccessContext): Promise<StoredCopyRecord[]> {
  const byTrip = new Map<string, PackageRow[]>();
  for (const r of await store.listAll()) byTrip.set(r.trip_id, [...(byTrip.get(r.trip_id) ?? []), r]);
  const out: StoredCopyRecord[] = [];
  for (const [tripId, rows] of byTrip) {
    if (!rows.every((r) => decideAccess(r, ctx).allowed)) continue;
    const r = rows[0];
    // decideAccess allowed every row: all three fields are known and equal the binding's.
    out.push({
      tripId,
      packageIds: rows.map((x) => x.package_id).sort(),
      identity: { api_base_url: r.api_base_url!, owner_id: r.owner_id!, server_instance_id: r.server_instance_id! },
    });
  }
  return out;
}

/**
 * After a CONFIRMED account erasure: removes the trip's copy (data, parts, keep decisions, retention choice) and
 * destroys its key only if, under the per-trip lock, every stored row still has exactly the recorded identity and
 * the recorded package ids. It does not look at the session (the erased account may no longer be signed in) and never
 * decrypts. 'gone': no row of the recorded identity is stored any more (rows of other identities, e.g. another
 * account's re-download of the same trip, are left alone, and so is the key they use); 'changed': a row of the
 * recorded identity is still stored but the trip's rows differ from the record, so nothing was removed.
 */
export function removeTripIfRecorded(store: PackageStore, rec: StoredCopyRecord): Promise<'removed' | 'gone' | 'changed'> {
  return exclusive(rec.tripId, async () => {
    const rows = await store.getPackages(rec.tripId);
    if (!rows.some((r) => sameIdentity(r, rec.identity))) return 'gone';
    const ids = rows.map((r) => r.package_id).sort();
    const same =
      rows.every((r) => sameIdentity(r, rec.identity)) &&
      ids.length === rec.packageIds.length &&
      ids.every((id, i) => id === rec.packageIds[i]);
    if (!same) return 'changed';
    await purgeTrip(store, rec.tripId);
    return 'removed';
  });
}

/** How long the manifest request of a legacy recovery may take before it counts as unreachable. */
export const RECOVERY_TIMEOUT_MS = 15_000;

export type RecoveryFailure =
  /** The session is not `verified` right now (recovery never runs offline or on a saved binding alone). */
  | 'not_verified'
  /** Nothing to recover: no active copy, already readable, a known field contradicts the binding, or another row of the trip is locked. */
  | 'not_recoverable'
  /** Another operation on this trip is running. */
  | 'busy'
  | 'not_found'
  /** 401, or 403 with an AUTH_REJECTION_CODES code: the session is rejected as everywhere else. */
  | 'unauthorized'
  | 'unreachable'
  | 'server_error'
  /** The manifest is unusable or names another trip. */
  | 'invalid_manifest'
  /** The server's current package is different content (package_id), so this copy cannot be matched to it. */
  | 'package_mismatch'
  /** The manifest names another server instance than the verified binding. */
  | 'server_mismatch'
  /** The sign-in changed during the check, or the row changed before it could be bound. */
  | 'identity_changed';

export type RecoveryResult = { status: 'recovered' } | { status: 'not_recovered'; reason: RecoveryFailure };

const notRecovered = (reason: RecoveryFailure): RecoveryResult => ({ status: 'not_recovered', reason });

/** A trip whose only obstacle is a legacy active row with NULL identity fields that do not contradict the binding. */
function legacyRecoverable(rows: readonly PackageRow[], ctx: Pick<AccessContext, 'state' | 'binding' | 'apiBaseUrl'>): boolean {
  const active = rows.find((r) => r.state === 'active');
  const b = ctx.binding;
  if (!active || !b) return false;
  const d = decideAccess(active, ctx);
  if (d.allowed || d.reason !== 'unknown_origin') return false;
  const known = bindingIdentity(ctx)!;
  const agrees = (['api_base_url', 'owner_id', 'server_instance_id'] as const).every((f) => active[f] === null || active[f] === known[f]);
  return agrees && rows.every((r) => r === active || decideAccess(r, ctx).allowed);
}

/**
 * Policy I: recover a legacy copy (any NULL identity field) for the current verified owner, only through a
 * server-verified package match and WITHOUT decrypting it. Runs under the per-trip lock:
 * 1. the session must be `verified` and the copy recoverable (`legacyRecoverable`): a known field that differs from
 *    the binding is never overwritten;
 * 2. the manifest is fetched authenticated as the verified owner; it must name this trip, carry exactly the stored
 *    (plaintext, content-addressed) package_id, and, if it names a server instance, the binding's instance;
 * 3. the generation and state are re-checked, then `bindLegacyIdentity` atomically fills only the NULL fields.
 * Any mismatch, 404, 401/403 (the session is rejected), network error or timeout changes nothing and returns the
 * reason. A copy whose content is no longer the server's current package cannot be recovered this way.
 */
export function recoverLegacyPackage(
  store: PackageStore,
  tripId: string,
  getManifest: (tripId: string) => Promise<unknown>,
  timeoutMs = RECOVERY_TIMEOUT_MS,
): Promise<RecoveryResult> {
  const start = getAccessContext();
  if (start.state !== 'verified' || !start.binding) return Promise.resolve(notRecovered('not_verified'));
  const identity = bindingIdentity(start) as { api_base_url: string; owner_id: string; server_instance_id: string };
  const sameSignIn = () => {
    const now = getAccessContext();
    return now.generation === start.generation && now.state === 'verified';
  };
  return exclusive(tripId, async () => {
    const rows = await store.getPackages(tripId);
    const active = rows.find((r) => r.state === 'active');
    if (!active || !legacyRecoverable(rows, start)) return notRecovered('not_recoverable');
    // The manifest request must go out with the credential the binding was verified with (review H1).
    if (session.credentialIsVerifiedNow() === false || !sameSignIn()) return notRecovered('identity_changed');
    let timer: ReturnType<typeof setTimeout> | undefined;
    let body: unknown;
    try {
      body = await Promise.race([
        getManifest(tripId),
        new Promise<never>((_, rej) => {
          timer = setTimeout(() => rej(new OfflineError('Manifest request timed out')), timeoutMs);
        }),
      ]);
    } catch (e) {
      if (e instanceof ApiError && isAuthRejection(e.status, e.code)) {
        if (getAccessContext().generation === start.generation) await session.reject();
        return notRecovered('unauthorized');
      }
      if (e instanceof ApiError && e.status === 404) return notRecovered('not_found');
      if (e instanceof OfflineError || e instanceof TypeError) return notRecovered('unreachable');
      return notRecovered('server_error');
    } finally {
      clearTimeout(timer);
    }
    let manifest: Manifest;
    try {
      manifest = validateManifest(body, tripId); // also requires manifest.trip_id === tripId
    } catch {
      return notRecovered('invalid_manifest');
    }
    if (manifest.package_id !== active.package_id) return notRecovered('package_mismatch');
    const sent = manifestInstance(manifest);
    if (sent !== null && sent !== identity.server_instance_id) return notRecovered('server_mismatch');
    if (!(await session.credentialIsVerified()) || !sameSignIn()) return notRecovered('identity_changed');
    const bound = await store.bindLegacyIdentity(tripId, active.package_id, identity);
    return bound ? { status: 'recovered' as const } : notRecovered('identity_changed');
  }).catch((e) => {
    if (e instanceof OfflinePackageError && e.code === 'BUSY') return notRecovered('busy');
    throw e;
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

/**
 * A copy the current identity may not read: no title, dates, version or identity, and nothing was decrypted.
 * `unknownOrigin` is present (true) only when the sole reason is a legacy copy with an unknown (NULL) identity field
 * whose known fields do not contradict the current verified binding, i.e. the only case `recoverLegacyPackage` can
 * resolve. It reveals nothing about which owner or server the copy belongs to.
 */
export type LockedCopy = { kind: 'locked'; tripId: string; packageId: string; sizeBytes: number; unknownOrigin?: true };
export type ReadableCopy = { kind: 'readable' } & CopySummary;
export type CopyView = ReadableCopy | LockedCopy;

/** Only the copies the current identity may read. */
export const readableCopies = (views: readonly CopyView[]): ReadableCopy[] => views.filter((v): v is ReadableCopy => v.kind === 'readable');

/**
 * A row is readable only if BOTH the live session and the caller's context (if any) allow it: a caller-supplied
 * context can only restrict access, never widen it (review LOW: repository trust).
 */
const allowedFor = (live: AccessContext, ctx: AccessContext | undefined) => (r: CopyIdentity) =>
  decideAccess(r, live).allowed && (ctx === undefined || decideAccess(r, ctx).allowed);

/**
 * What is on this device, per trip. Access is decided BEFORE anything is decrypted: a trip is readable only when every
 * stored row of it belongs to the current identity (offline/access.ts); only then is its manifest decrypted. The live
 * session is always checked (an explicit `ctx` may only restrict), and re-read afterwards: a changed generation locks
 * everything listed.
 */
export async function listCopies(store: PackageStore, ctx?: AccessContext, onlyTrip?: string): Promise<CopyView[]> {
  const live = getAccessContext();
  const c = ctx ?? live;
  const allowed = allowedFor(live, ctx);
  const byTrip = new Map<string, PackageRow[]>();
  const all = onlyTrip === undefined ? await store.listAll() : await store.getPackages(onlyTrip);
  for (const r of all) byTrip.set(r.trip_id, [...(byTrip.get(r.trip_id) ?? []), r]);
  const locked = async (tripId: string, packageId: string, unknownOrigin = false): Promise<LockedCopy> => ({
    kind: 'locked',
    tripId,
    packageId,
    sizeBytes: await store.sizeBytes(tripId),
    ...(unknownOrigin ? { unknownOrigin: true as const } : {}),
  });
  const out: { view: CopyView; order: string }[] = [];
  for (const [tripId, rows] of byTrip) {
    const active = rows.find((r) => r.state === 'active');
    const row = active ?? rows[0];
    const order = active?.activated_at ?? '';
    if (!rows.every(allowed)) {
      const recoverable = legacyRecoverable(rows, c) && (ctx === undefined || legacyRecoverable(rows, live));
      out.push({ view: await locked(tripId, row.package_id, recoverable), order });
      continue;
    }
    const m = await openManifest(row);
    out.push({
      order,
      view: {
        kind: 'readable',
        tripId,
        state: !active ? 'interrupted' : m ? 'ok' : 'damaged',
        packageId: row.package_id,
        title: m?.title ?? null,
        startDate: m?.trip_start_date ?? null,
        endDate: m?.trip_end_date ?? null,
        // Identity of the ACTIVE copy only: an unfinished download is never matched to a server by the planner
        // (access above still uses every row's recorded identity).
        apiBaseUrl: active?.api_base_url ?? null,
        ownerId: active?.owner_id ?? null,
        serverInstanceId: active?.server_instance_id ?? null,
        versionId: m?.version_id ?? null,
        versionNumber: m?.version_number ?? null,
        totalBytes: m?.total_bytes ?? null,
        activatedAt: active?.activated_at ?? null,
        lastCheckedAt: active?.last_checked_at ?? null,
      },
    });
  }
  const sorted = out.sort((a, b) => b.order.localeCompare(a.order)).map((x) => x.view);
  if (getAccessContext().generation !== live.generation) {
    // The identity changed while listing: nothing decrypted for the previous one is returned.
    return Promise.all(sorted.map((v) => (v.kind === 'locked' ? v : locked(v.tripId, v.packageId))));
  }
  return sorted;
}

/**
 * What a locked-copy screen may know about ONE trip, read without decrypting anything (no other trip is touched):
 * its stored size and whether it is a recoverable legacy copy. null when nothing is stored or the copy is readable.
 */
export async function lockedCopyInfo(store: PackageStore, tripId: string): Promise<{ sizeBytes: number; unknownOrigin: boolean } | null> {
  const ctx = getAccessContext();
  const rows = await store.getPackages(tripId);
  if (rows.length === 0 || rows.every((r) => decideAccess(r, ctx).allowed)) return null;
  return { sizeBytes: await store.sizeBytes(tripId), unknownOrigin: legacyRecoverable(rows, ctx) };
}

export async function copyFor(store: PackageStore, tripId: string, ctx?: AccessContext): Promise<CopyView | null> {
  // Only this trip's rows are read (and, if readable, only its manifest decrypted).
  return (await listCopies(store, ctx, tripId)).find((c) => c.tripId === tripId) ?? null;
}

export type LoadResult =
  | { status: 'none' }
  /** Saved on this device but not readable by the current identity; nothing was decrypted. */
  | { status: 'locked' }
  | { status: 'corrupt' }
  | { status: 'error'; message: string }
  | { status: 'ok'; trip: OfflineTrip };

/**
 * Reads the active package for display. Access is checked before decrypting; without an explicit `ctx` it is
 * checked again afterwards, so a sign-out or account switch during the read returns `locked` and drops the text.
 * Any failed integrity check returns `corrupt`: partial data is never shown.
 */
export async function loadOfflineTrip(store: PackageStore, tripId: string, ctx?: AccessContext): Promise<LoadResult> {
  const live = getAccessContext();
  const allowed = allowedFor(live, ctx);
  // Any failure that does not PROVE the copy unreadable (database busy, keystore unavailable…) is reported as an
  // error to retry; only definitive failures are "corrupt". Nothing here ever deletes data.
  let active;
  let manifest: Manifest | null;
  const texts: Partial<Record<PartName, string>> = {};
  try {
    active = await store.readActive(tripId);
    if (!active) return { status: 'none' };
    if (!allowed(active.row)) return { status: 'locked' };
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
  const now = getAccessContext();
  if (now.generation !== live.generation || !decideAccess(active.row, now).allowed) return { status: 'locked' };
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
 * Startup housekeeping: removes only parts left without a package row (crash leftovers). It never removes a copy:
 * not because of the trip's age (old copies get a storage recommendation instead, offline/retention.ts), and not
 * because of anything the server lists or fails to list. Only the user, or a confirmed deletion from the copy's own
 * server (offline/reconcile.ts), removes a copy. Always returns [] (no trip removed); `_now` is kept for callers.
 */
export async function sweep(store: PackageStore, _now?: Date): Promise<string[]> {
  await store.deleteOrphans();
  return [];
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
