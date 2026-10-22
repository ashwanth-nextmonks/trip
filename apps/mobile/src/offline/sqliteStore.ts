import * as SQLite from 'expo-sqlite';

import type { PackageRow, PackageStore, PartName } from './types';

// App-private SQLite database. Payloads and the manifest are sealed (see crypto.ts); only ids, state, the trip end
// date (retention) and timestamps are in clear. SQLite gives crash-safe, atomic activation. secure_delete zeroes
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
);`;

const PKGS = 'offline_packages_v2';
const PARTS = 'offline_parts_v2';

let dbPromise: Promise<SQLite.SQLiteDatabase> | null = null;

function db(): Promise<SQLite.SQLiteDatabase> {
  if (!dbPromise) {
    dbPromise = (async () => {
      const d = await SQLite.openDatabaseAsync('offline-packages.db');
      await d.execAsync(SCHEMA);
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

export const sqliteStore: PackageStore = {
  async getPackages(tripId) {
    return (await db()).getAllAsync<PackageRow>(`SELECT * FROM ${PKGS} WHERE trip_id = ?`, tripId);
  },
  async listAll() {
    return (await db()).getAllAsync<PackageRow>(`SELECT * FROM ${PKGS} ORDER BY trip_id, state`);
  },
  async putStaging(r) {
    await (await db()).runAsync(
      `INSERT OR IGNORE INTO ${PKGS} (trip_id, package_id, state, manifest_sealed, trip_end_date) VALUES (?, ?, 'staging', ?, ?)`,
      r.trip_id, r.package_id, r.manifest_sealed, r.trip_end_date,
    );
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
    const d = await db();
    let out: Awaited<ReturnType<PackageStore['readActive']>> = null;
    await d.withTransactionAsync(async () => {
      const row = await d.getFirstAsync<PackageRow>(`SELECT * FROM ${PKGS} WHERE trip_id = ? AND state = 'active'`, tripId);
      if (!row) return;
      const parts: Partial<Record<PartName, string>> = {};
      for (const p of await d.getAllAsync<{ name: PartName; payload: string }>(
        `SELECT name, payload FROM ${PARTS} WHERE trip_id = ? AND package_id = ?`, tripId, row.package_id,
      )) {
        parts[p.name] = p.payload;
      }
      out = { row, parts };
    });
    return out;
  },
  async deletePackage(tripId, packageId) {
    const d = await db();
    await d.runAsync(`DELETE FROM ${PARTS} WHERE trip_id = ? AND package_id = ?`, tripId, packageId);
    await d.runAsync(`DELETE FROM ${PKGS} WHERE trip_id = ? AND package_id = ?`, tripId, packageId);
    await scrub(d);
  },
  async activate(tripId, packageId, activatedAt) {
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
        `UPDATE ${PKGS} SET state = 'active', activated_at = ?, last_checked_at = ? WHERE trip_id = ? AND package_id = ? AND state = 'staging'`,
        activatedAt, activatedAt, tripId, packageId,
      );
      if (res.changes !== 1) throw new Error('activation target missing');
    });
    await scrub(d);
  },
  async touch(tripId, packageId, checkedAt) {
    await (await db()).runAsync(`UPDATE ${PKGS} SET last_checked_at = ? WHERE trip_id = ? AND package_id = ?`, checkedAt, tripId, packageId);
  },
  async deleteTrip(tripId) {
    const d = await db();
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
    await d.runAsync(`DELETE FROM ${PARTS}`);
    await d.runAsync(`DELETE FROM ${PKGS}`);
    await scrub(d);
    try {
      await d.execAsync('VACUUM');
    } catch {
      // VACUUM needs free space; rows are already deleted, zeroed and their keys destroyed by the caller
    }
  },
};
