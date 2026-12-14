import * as SQLite from 'expo-sqlite';

import type { CopyIdentity, KeepDecision, PackageRow, PackageStore, PartName, RetentionChoice } from './types';

// App-private SQLite database. Payloads and the manifest are sealed (see crypto.ts); only ids, state, timestamps of
// this device's own downloads and checks, the server identity a copy came from, keep decisions and retention choices
// are in clear. No trip date is: the legacy `trip_end_date` column is always '' (the end date is read from the sealed
// manifest, so a locked copy reveals none). SQLite gives crash-safe, atomic activation. secure_delete zeroes
// deleted content and the WAL is truncated after deletions, so removed (already unreadable) ciphertext does not
// linger. Android backup of this database is disabled in app.json.
const SCHEMA = `
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA secure_delete = ON;
DROP TABLE IF EXISTS offline_parts;
DROP TABLE IF EXISTS offline_packages;
CREATE TABLE IF NOT EXISTS offline_packages_v2 (
  trip_id TEXT NOT NULL,
  package_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('staging', 'active')),
  manifest_sealed TEXT NOT NULL,
  trip_end_date TEXT NOT NULL,
  activated_at TEXT,
  last_checked_at TEXT,
  PRIMARY KEY (trip_id, package_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_package_v2 ON offline_packages_v2 (trip_id) WHERE state = 'active';
CREATE TABLE IF NOT EXISTS offline_parts_v2 (
  trip_id TEXT NOT NULL,
  package_id TEXT NOT NULL,
  name TEXT NOT NULL,
  payload TEXT NOT NULL,
  PRIMARY KEY (trip_id, package_id, name),
  FOREIGN KEY (trip_id, package_id) REFERENCES offline_packages_v2 (trip_id, package_id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS offline_keep_decisions (
  trip_id TEXT NOT NULL,
  server_key TEXT NOT NULL,
  server_instance_id TEXT,
  decided_at TEXT NOT NULL,
  PRIMARY KEY (trip_id, server_key)
);`;

const PKGS = 'offline_packages_v2';
const PARTS = 'offline_parts_v2';
const DECISIONS = 'offline_keep_decisions';
const RETENTION = 'offline_retention_choices';
/** Bumped by `migrate`; databases at an older version are upgraded step by step (see `migrate`). */
export const SCHEMA_VERSION = 3;
const IDENTITY_COLUMNS = ['api_base_url', 'owner_id', 'server_instance_id'] as const;

/**
 * Idempotent upgrades guarded by PRAGMA user_version; an interrupted upgrade simply completes on the next open. No
 * step drops a row; versions 1 and 2 are additive, version 3 rewrites one column that nothing reads.
 * - Version 1 adds the server identity columns (nullable: rows that existed before stay NULL = unknown = locked).
 * - Version 2 adds the retention-choice table (WP-OFFLINE-GAPS slice 7: age never deletes a copy; an old copy only
 *   gets a storage recommendation, and the user's Keep / Decide later answer is stored here).
 * - Version 3 blanks the clear `trip_end_date` (WP-OFFLINE-GAPS-FINAL metadata privacy). The value was never read
 *   back: the end date comes from the sealed manifest. Rows, parts, identities and decisions are kept as they are.
 */
async function migrate(d: SQLite.SQLiteDatabase): Promise<void> {
  const v = (await d.getFirstAsync<{ user_version: number }>('PRAGMA user_version'))?.user_version ?? 0;
  if (v >= SCHEMA_VERSION) return blankEndDates(d);
  if (v < 1) {
    const have = new Set((await d.getAllAsync<{ name: string }>(`PRAGMA table_info(${PKGS})`)).map((c) => c.name));
    for (const col of IDENTITY_COLUMNS) if (!have.has(col)) await d.execAsync(`ALTER TABLE ${PKGS} ADD COLUMN ${col} TEXT`);
  }
  if (v < 2) {
    await d.execAsync(`CREATE TABLE IF NOT EXISTS ${RETENTION} (
      trip_id TEXT PRIMARY KEY NOT NULL,
      package_id TEXT NOT NULL,
      choice TEXT NOT NULL CHECK (choice IN ('keep', 'later')),
      decided_at TEXT NOT NULL,
      remind_after TEXT NOT NULL
    )`);
  }
  await blankEndDates(d);
  await d.execAsync(`PRAGMA user_version = ${SCHEMA_VERSION}`);
}

/**
 * Version 3, and again on every open: an older build installed over a v3 database writes the date again and leaves
 * user_version at 3.
 */
async function blankEndDates(d: SQLite.SQLiteDatabase): Promise<void> {
  const res = await d.runAsync(`UPDATE ${PKGS} SET trip_end_date = '' WHERE trip_end_date <> ''`);
  if (res.changes) await scrub(d); // secure_delete zeroes the old cells; also drop them from the WAL
}

let dbPromise: Promise<SQLite.SQLiteDatabase> | null = null;

function db(): Promise<SQLite.SQLiteDatabase> {
  if (!dbPromise) {
    dbPromise = (async () => {
      const d = await SQLite.openDatabaseAsync('offline-packages.db');
      await d.execAsync(SCHEMA);
      await migrate(d);
      return d;
    })();
    dbPromise.catch(() => {
      dbPromise = null; // retry the open next time instead of caching the failure for the session
    });
  }
  return dbPromise;
}

async function scrub(d: SQLite.SQLiteDatabase): Promise<void> {
  try {
    await d.execAsync('PRAGMA wal_checkpoint(TRUNCATE);');
  } catch {
    // best effort: deleted rows are already zeroed by secure_delete and their keys destroyed
  }
}

/**
 * Every operation on the shared connection runs one at a time. expo-sqlite's shared connection has no isolation:
 * two overlapping callers interleave inside each other's transactions (on 2026-10-22 two offline screens opening
 * at once failed with "cannot start a transaction within a transaction" / "cannot rollback - no transaction is
 * active"). Serialising here makes every store method atomic with respect to the others.
 */
let queue: Promise<unknown> = Promise.resolve();
function serial<T>(op: () => Promise<T>): Promise<T> {
  const run = queue.then(op, op);
  queue = run.catch(() => undefined);
  return run;
}

const impl: PackageStore = {
  async getPackages(tripId) {
    return (await db()).getAllAsync<PackageRow>(`SELECT * FROM ${PKGS} WHERE trip_id = ?`, tripId);
  },
  async listAll() {
    return (await db()).getAllAsync<PackageRow>(`SELECT * FROM ${PKGS} ORDER BY trip_id, state`);
  },
  async putStaging(r) {
    await (await db()).runAsync(
      `INSERT OR IGNORE INTO ${PKGS} (trip_id, package_id, state, manifest_sealed, trip_end_date, api_base_url, owner_id, server_instance_id)
       VALUES (?, ?, 'staging', ?, '', ?, ?, ?)`,
      r.trip_id, r.package_id, r.manifest_sealed, r.api_base_url ?? null, r.owner_id ?? null, r.server_instance_id ?? null,
    );
  },
  async sizeBytes(tripId) {
    const r = await (await db()).getFirstAsync<{ n: number | null }>(
      `SELECT COALESCE((SELECT SUM(length(manifest_sealed)) FROM ${PKGS} WHERE trip_id = ?), 0)
            + COALESCE((SELECT SUM(length(payload)) FROM ${PARTS} WHERE trip_id = ?), 0) AS n`,
      tripId, tripId,
    );
    return Number(r?.n ?? 0);
  },
  async getPart(tripId, packageId, name: PartName) {
    const r = await (await db()).getFirstAsync<{ payload: string }>(
      `SELECT payload FROM ${PARTS} WHERE trip_id = ? AND package_id = ? AND name = ?`, tripId, packageId, name,
    );
    return r?.payload ?? null;
  },
  async putPart(tripId, packageId, name, payload) {
    const res = await (await db()).runAsync(
      `INSERT OR REPLACE INTO ${PARTS} (trip_id, package_id, name, payload)
       SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM ${PKGS} WHERE trip_id = ? AND package_id = ? AND state = 'staging')`,
      tripId, packageId, name, payload, tripId, packageId,
    );
    return res.changes === 1;
  },
  async readActive(tripId) {
    // One statement: SQLite reads it from a single consistent snapshot, so no explicit transaction is needed.
    const rows = await (await db()).getAllAsync<PackageRow & { part_name: PartName | null; part_payload: string | null }>(
      `SELECT p.*, x.name AS part_name, x.payload AS part_payload
         FROM ${PKGS} p LEFT JOIN ${PARTS} x ON x.trip_id = p.trip_id AND x.package_id = p.package_id
        WHERE p.trip_id = ? AND p.state = 'active'`,
      tripId,
    );
    if (rows.length === 0) return null;
    const { part_name: _n, part_payload: _p, ...row } = rows[0];
    const parts: Partial<Record<PartName, string>> = {};
    for (const r of rows) if (r.part_name && r.part_payload !== null) parts[r.part_name] = r.part_payload;
    return { row: row as PackageRow, parts };
  },
  async deletePackage(tripId, packageId) {
    const d = await db();
    await d.runAsync(`DELETE FROM ${PARTS} WHERE trip_id = ? AND package_id = ?`, tripId, packageId);
    await d.runAsync(`DELETE FROM ${PKGS} WHERE trip_id = ? AND package_id = ?`, tripId, packageId);
    await scrub(d);
  },
  async activate(tripId, packageId, activatedAt, identity: CopyIdentity) {
    const d = await db();
    await d.withExclusiveTransactionAsync(async (tx) => {
      // expo-sqlite runs exclusive transactions on a separate connection, where the pragmas set at open time do not
      // apply: enable secure_delete here and delete the old parts explicitly instead of relying on the cascade.
      await tx.execAsync('PRAGMA secure_delete = ON;');
      const old = await tx.getAllAsync<{ package_id: string }>(`SELECT package_id FROM ${PKGS} WHERE trip_id = ? AND state = 'active'`, tripId);
      for (const o of old) {
        await tx.runAsync(`DELETE FROM ${PARTS} WHERE trip_id = ? AND package_id = ?`, tripId, o.package_id);
        await tx.runAsync(`DELETE FROM ${PKGS} WHERE trip_id = ? AND package_id = ?`, tripId, o.package_id);
      }
      const res = await tx.runAsync(
        `UPDATE ${PKGS} SET state = 'active', activated_at = ?, last_checked_at = ?, api_base_url = ?, owner_id = ?, server_instance_id = ?
          WHERE trip_id = ? AND package_id = ? AND state = 'staging'`,
        activatedAt, activatedAt, identity.api_base_url, identity.owner_id, identity.server_instance_id, tripId, packageId,
      );
      if (res.changes !== 1) throw new Error('activation target missing');
    });
    await scrub(d);
  },
  async touch(tripId, packageId, checkedAt) {
    await (await db()).runAsync(`UPDATE ${PKGS} SET last_checked_at = ? WHERE trip_id = ? AND package_id = ?`, checkedAt, tripId, packageId);
  },
  async backfillInstance(tripId, packageId, instanceId, apiBaseUrl, ownerId) {
    await (await db()).runAsync(
      `UPDATE ${PKGS} SET server_instance_id = ?
        WHERE trip_id = ? AND package_id = ? AND server_instance_id IS NULL AND api_base_url = ? AND owner_id = ?`,
      instanceId, tripId, packageId, apiBaseUrl, ownerId,
    );
  },
  async bindLegacyIdentity(tripId, packageId, id) {
    // One statement, so atomic: fills NULL fields only, and only when every known field already equals the binding.
    const res = await (await db()).runAsync(
      `UPDATE ${PKGS}
          SET api_base_url = COALESCE(api_base_url, ?), owner_id = COALESCE(owner_id, ?), server_instance_id = COALESCE(server_instance_id, ?)
        WHERE trip_id = ? AND package_id = ? AND state = 'active'
          AND (api_base_url IS NULL OR owner_id IS NULL OR server_instance_id IS NULL)
          AND (api_base_url IS NULL OR api_base_url = ?)
          AND (owner_id IS NULL OR owner_id = ?)
          AND (server_instance_id IS NULL OR server_instance_id = ?)`,
      id.api_base_url, id.owner_id, id.server_instance_id, tripId, packageId, id.api_base_url, id.owner_id, id.server_instance_id,
    );
    return res.changes === 1;
  },
  async deleteTrip(tripId) {
    const d = await db();
    await d.runAsync(`DELETE FROM ${RETENTION} WHERE trip_id = ?`, tripId);
    await d.runAsync(`DELETE FROM ${DECISIONS} WHERE trip_id = ?`, tripId);
    await d.runAsync(`DELETE FROM ${PKGS} WHERE trip_id = ?`, tripId);
    await d.runAsync(`DELETE FROM ${PARTS} WHERE trip_id = ?`, tripId); // belt and braces besides the cascade
    await scrub(d);
  },
  async deleteOrphans() {
    const d = await db();
    const res = await d.runAsync(
      `DELETE FROM ${PARTS} WHERE NOT EXISTS (SELECT 1 FROM ${PKGS} p WHERE p.trip_id = ${PARTS}.trip_id AND p.package_id = ${PARTS}.package_id)`,
    );
    if (res.changes) await scrub(d);
    return res.changes;
  },
  async deleteAll() {
    const d = await db();
    await d.runAsync(`DELETE FROM ${RETENTION}`);
    await d.runAsync(`DELETE FROM ${DECISIONS}`);
    await d.runAsync(`DELETE FROM ${PARTS}`);
    await d.runAsync(`DELETE FROM ${PKGS}`);
    await scrub(d);
    try {
      await d.execAsync('VACUUM');
    } catch {
      // VACUUM needs free space; rows are already deleted, zeroed and their keys destroyed by the caller
    }
  },
  async getDecisions() {
    return (await db()).getAllAsync<KeepDecision>(`SELECT trip_id, server_key, server_instance_id, decided_at FROM ${DECISIONS}`);
  },
  async putDecision(x) {
    // Only while the trip still has a copy here: a decision must never outlive the copy it is about.
    await (await db()).runAsync(
      `INSERT OR REPLACE INTO ${DECISIONS} (trip_id, server_key, server_instance_id, decided_at)
       SELECT ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM ${PKGS} WHERE trip_id = ?)`,
      x.trip_id, x.server_key, x.server_instance_id, x.decided_at, x.trip_id,
    );
  },
  async deleteDecision(tripId, serverKey) {
    const d = await db();
    if (serverKey === undefined) await d.runAsync(`DELETE FROM ${DECISIONS} WHERE trip_id = ?`, tripId);
    else await d.runAsync(`DELETE FROM ${DECISIONS} WHERE trip_id = ? AND server_key = ?`, tripId, serverKey);
  },
  async getRetentionChoices() {
    return (await db()).getAllAsync<RetentionChoice>(`SELECT trip_id, package_id, choice, decided_at, remind_after FROM ${RETENTION}`);
  },
  async putRetentionChoice(c) {
    // Only while that package is the trip's active copy: a choice is never stored for a copy that is gone or replaced.
    await (await db()).runAsync(
      `INSERT OR REPLACE INTO ${RETENTION} (trip_id, package_id, choice, decided_at, remind_after)
       SELECT ?, ?, ?, ?, ? WHERE EXISTS (SELECT 1 FROM ${PKGS} WHERE trip_id = ? AND package_id = ? AND state = 'active')`,
      c.trip_id, c.package_id, c.choice, c.decided_at, c.remind_after, c.trip_id, c.package_id,
    );
  },
  async deleteRetentionChoice(tripId) {
    await (await db()).runAsync(`DELETE FROM ${RETENTION} WHERE trip_id = ?`, tripId);
  },
};

const wrapped = Object.fromEntries(
  Object.entries(impl).map(([name, fn]) => [name, (...args: unknown[]) => serial(() => (fn as (...a: unknown[]) => Promise<unknown>)(...args))]),
) as unknown as PackageStore;

export const sqliteStore: PackageStore = wrapped;
