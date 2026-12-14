/**
 * The REAL sqliteStore against a real SQLite engine (sql.js) with expo-sqlite's transaction semantics.
 * Regression for the emulator failure of 2026-10-22: opening the offline copy while another read was in flight
 * failed with "cannot start a transaction within a transaction" (and, on the other screen,
 * "cannot rollback - no transaction is active"), although the database was valid.
 */
import * as SecureStore from 'expo-secure-store';

import { destroyKey, forgetCachedKeys } from '../offline/crypto';
import { downloadPackage, loadOfflineTrip, removeTrip } from '../offline/package';
import type { PackageStore } from '../offline/types';
import { NOW, OTHER, TRIP, fakeIo } from '../test-utils/offline';

/* eslint-disable @typescript-eslint/no-require-imports -- per-test module isolation needs require() */
jest.unmock('../offline/sqliteStore');
jest.mock('expo-sqlite', () => require('../test-utils/sqljsExpo'));

let store: PackageStore;
const IDENTITY = { api_base_url: 'https://api.synthetic.invalid', owner_id: 'owner-1', server_instance_id: 'instance-1' };

beforeEach(() => {
  jest.isolateModules(() => {
    // A fresh store module per test (it caches its database handle and queue) and an empty database for it.
    require('expo-sqlite').resetDatabases();
    store = require('../offline/sqliteStore').sqliteStore;
  });
});

afterEach(async () => {
  await destroyKey(TRIP);
  await destroyKey(OTHER);
});

describe('real SQLite store under concurrency', () => {
  it('opening an EMPTY store from several screens at once never errors (the exact emulator case)', async () => {
    const results = await Promise.all([1, 2, 3].map(() => loadOfflineTrip(store, TRIP)));
    expect(results.map((r) => r.status)).toEqual(['none', 'none', 'none']);
  });

  it('opening a saved copy from several screens at once returns the copy every time', async () => {
    await downloadPackage(store, fakeIo(), TRIP);
    const results = await Promise.all([1, 2, 3, 4].map(() => loadOfflineTrip(store, TRIP)));
    expect(results.map((r) => r.status)).toEqual(['ok', 'ok', 'ok', 'ok']);
  });

  it('a screen load during a refresh neither fails nor damages the copy', async () => {
    await downloadPackage(store, fakeIo('a'), TRIP);
    const io = fakeIo('b');
    const loads: Promise<unknown>[] = [];
    io.onPart = async () => {
      loads.push(loadOfflineTrip(store, TRIP));
    };
    await downloadPackage(store, io, TRIP);
    const statuses = (await Promise.all(loads)).map((r) => (r as { status: string }).status);
    expect(statuses.every((s) => s === 'ok')).toBe(true);
    const after = await loadOfflineTrip(store, TRIP);
    expect(after.status === 'ok' && after.trip.itinerary.itinerary.days[1].note).toBe('Day note b');
  });

  it('replacing a copy leaves exactly one package with its three parts', async () => {
    await downloadPackage(store, fakeIo('a'), TRIP);
    await downloadPackage(store, fakeIo('b'), TRIP);
    const rows = await store.listAll();
    expect(rows.map((r) => r.state)).toEqual(['active']);
    for (const name of ['itinerary', 'places', 'bookings'] as const) {
      expect(await store.getPart(TRIP, rows[0].package_id, name)).not.toBeNull();
    }
    expect(await store.deleteOrphans()).toBe(0);
  });

  it('a transient keystore failure during a refresh never deletes a valid copy', async () => {
    await downloadPackage(store, fakeIo('a'), TRIP);
    forgetCachedKeys(); // as after an app restart
    const spy = jest.spyOn(SecureStore, 'getItemAsync').mockRejectedValueOnce(new Error('Keystore temporarily unavailable'));
    const io = fakeIo('b');
    await expect(downloadPackage(store, io, TRIP)).rejects.toThrow('Keystore temporarily unavailable');
    spy.mockRestore();
    const still = await loadOfflineTrip(store, TRIP);
    expect(still.status === 'ok' && still.trip.itinerary.itinerary.days[1].note).toBe('Day note a');
  });

  it('a transient keystore failure while opening reports an error, not a damaged or missing copy', async () => {
    await downloadPackage(store, fakeIo('a'), TRIP);
    forgetCachedKeys();
    const spy = jest.spyOn(SecureStore, 'getItemAsync').mockRejectedValueOnce(new Error('Keystore temporarily unavailable'));
    const r = await loadOfflineTrip(store, TRIP);
    spy.mockRestore();
    expect(r.status).toBe('error');
    expect((await loadOfflineTrip(store, TRIP)).status).toBe('ok'); // and the copy is intact afterwards
  });

  it('writes overlapping an activation wait their turn instead of failing with "database is locked"', async () => {
    const at = NOW.toISOString();
    await store.putStaging({ trip_id: TRIP, package_id: 'p1', manifest_sealed: 'sealed' });
    await store.putStaging({ trip_id: OTHER, package_id: 'p2', manifest_sealed: 'sealed' });
    await Promise.all([store.activate(TRIP, 'p1', at, IDENTITY), store.touch(OTHER, 'p2', at), store.deleteOrphans(), store.readActive(TRIP)]);
    expect((await store.readActive(TRIP))?.row.state).toBe('active');
    expect((await store.getPackages(OTHER))[0].last_checked_at).toBe(at);
  });

  it('a failed operation does not block the operations queued after it', async () => {
    const failing = store.activate(TRIP, 'missing', NOW.toISOString(), IDENTITY);
    const next = store.listAll();
    await expect(failing).rejects.toThrow('activation target missing');
    await expect(next).resolves.toEqual([]);
  });

  it('removal and reads interleave safely', async () => {
    await downloadPackage(store, fakeIo(), TRIP);
    const [, r] = await Promise.all([removeTrip(store, TRIP), loadOfflineTrip(store, TRIP)]);
    expect(['ok', 'none']).toContain(r.status);
    expect((await loadOfflineTrip(store, TRIP)).status).toBe('none');
  });
});

describe('real SQLite store: server identity and keep decisions (WP-OFFLINE)', () => {
  const decision = (trip_id: string, server_key = 'k1') => ({ trip_id, server_key, server_instance_id: null, decided_at: NOW.toISOString() });

  it('a database from before the identity columns is upgraded once; its copies read as identity unknown (NULL)', async () => {
    let fresh!: PackageStore;
    let SQLite!: { openDatabaseAsync: (n: string) => Promise<{ execAsync(s: string): Promise<void>; getAllAsync<T>(s: string): Promise<T[]> }> };
    jest.isolateModules(() => {
      // Same module registry for both, so they share one fake engine; the store opens its database lazily.
      SQLite = require('expo-sqlite');
      (SQLite as unknown as { resetDatabases(): void }).resetDatabases();
      fresh = require('../offline/sqliteStore').sqliteStore;
    });
    const old = await SQLite.openDatabaseAsync('offline-packages.db');
    await old.execAsync(`
      CREATE TABLE offline_packages_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('staging', 'active')), manifest_sealed TEXT NOT NULL, trip_end_date TEXT NOT NULL,
        activated_at TEXT, last_checked_at TEXT, PRIMARY KEY (trip_id, package_id));
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p-old', 'active', 'sealed', '2026-10-27', '${NOW.toISOString()}', NULL);`);
    const [row] = await fresh.listAll();
    expect(row).toMatchObject({ trip_id: TRIP, package_id: 'p-old', api_base_url: null, owner_id: null, server_instance_id: null });
    // Was { user_version: 1 }; WP-OFFLINE-GAPS slice 7 adds the additive version 2 (retention choices) on top, and version 3 (no clear end date).
    expect(await old.getAllAsync<{ user_version: number }>('PRAGMA user_version')).toEqual([{ user_version: 3 }]);
    // and the decision table exists and works against the upgraded rows
    await fresh.putDecision(decision(TRIP));
    expect(await fresh.getDecisions()).toEqual([decision(TRIP)]);
  });

  it('activation stores the identity; backfill only fills a NULL instance for the same URL and owner', async () => {
    await store.putStaging({ trip_id: TRIP, package_id: 'p1', manifest_sealed: 'sealed' });
    expect((await store.getPackages(TRIP))[0]).toMatchObject({ api_base_url: null, owner_id: null, server_instance_id: null });
    await store.activate(TRIP, 'p1', NOW.toISOString(), { ...IDENTITY, server_instance_id: null });
    await store.backfillInstance(TRIP, 'p1', 'x', 'https://other.synthetic.invalid', 'owner-1');
    await store.backfillInstance(TRIP, 'p1', 'x', IDENTITY.api_base_url, 'owner-2');
    expect((await store.getPackages(TRIP))[0].server_instance_id).toBeNull();
    await store.backfillInstance(TRIP, 'p1', 'fresh', IDENTITY.api_base_url, 'owner-1');
    await store.backfillInstance(TRIP, 'p1', 'later', IDENTITY.api_base_url, 'owner-1');
    expect((await store.getPackages(TRIP))[0]).toMatchObject({ ...IDENTITY, server_instance_id: 'fresh' });
  });

  it('a version-1 database is upgraded to version 2 additively: packages, parts, identities and decisions survive', async () => {
    let fresh!: PackageStore;
    let SQLite!: { openDatabaseAsync: (n: string) => Promise<{ execAsync(s: string): Promise<void>; getAllAsync<T>(s: string): Promise<T[]> }> };
    jest.isolateModules(() => {
      SQLite = require('expo-sqlite');
      (SQLite as unknown as { resetDatabases(): void }).resetDatabases();
      fresh = require('../offline/sqliteStore').sqliteStore;
    });
    const old = await SQLite.openDatabaseAsync('offline-packages.db');
    // Exactly what a version-1 build created (its SCHEMA plus the version-1 identity columns).
    await old.execAsync(`
      CREATE TABLE offline_packages_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('staging', 'active')), manifest_sealed TEXT NOT NULL, trip_end_date TEXT NOT NULL,
        activated_at TEXT, last_checked_at TEXT, api_base_url TEXT, owner_id TEXT, server_instance_id TEXT, PRIMARY KEY (trip_id, package_id));
      CREATE TABLE offline_parts_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (trip_id, package_id, name));
      CREATE TABLE offline_keep_decisions (trip_id TEXT NOT NULL, server_key TEXT NOT NULL, server_instance_id TEXT, decided_at TEXT NOT NULL,
        PRIMARY KEY (trip_id, server_key));
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p-v1', 'active', 'sealed', '2025-01-02', '${NOW.toISOString()}', NULL,
        'https://api.synthetic.invalid', 'owner-1', 'instance-1');
      INSERT INTO offline_parts_v2 VALUES ('${TRIP}', 'p-v1', 'itinerary', 'sealed-part');
      INSERT INTO offline_keep_decisions VALUES ('${TRIP}', 'k1', NULL, '${NOW.toISOString()}');
      PRAGMA user_version = 1;`);
    expect(await fresh.listAll()).toEqual([
      expect.objectContaining({ trip_id: TRIP, package_id: 'p-v1', trip_end_date: '' /* blanked by version 3 */, ...IDENTITY }),
    ]);
    expect(await fresh.getPart(TRIP, 'p-v1', 'itinerary')).toBe('sealed-part');
    expect(await fresh.getDecisions()).toEqual([{ trip_id: TRIP, server_key: 'k1', server_instance_id: null, decided_at: NOW.toISOString() }]);
    expect(await old.getAllAsync<{ user_version: number }>('PRAGMA user_version')).toEqual([{ user_version: 3 }]);
    // The new table works, enforces its CHECK, and needs the active package it is about.
    const choice = { trip_id: TRIP, package_id: 'p-v1', choice: 'keep' as const, decided_at: NOW.toISOString(), remind_after: '2027-04-20T08:00:00.000Z' };
    await fresh.putRetentionChoice({ ...choice, package_id: 'not-stored' });
    expect(await fresh.getRetentionChoices()).toEqual([]);
    await fresh.putRetentionChoice(choice);
    expect(await fresh.getRetentionChoices()).toEqual([choice]);
    await expect(old.execAsync(`INSERT OR REPLACE INTO offline_retention_choices VALUES ('${TRIP}', 'p-v1', 'forever', 'x', 'y')`)).rejects.toThrow(/CHECK/);
    // Opening again is a no-op (already at version 2): nothing is dropped.
    expect((await fresh.listAll()).length).toBe(1);
  });

  it('retention choices are removed with the copy and with every copy', async () => {
    const at = NOW.toISOString();
    for (const [trip, pkg] of [[TRIP, 'p1'], [OTHER, 'p2']]) {
      await store.putStaging({ trip_id: trip, package_id: pkg, manifest_sealed: 'sealed' });
      await store.activate(trip, pkg, at, IDENTITY);
      await store.putRetentionChoice({ trip_id: trip, package_id: pkg, choice: 'later', decided_at: at, remind_after: at });
    }
    expect((await store.getRetentionChoices()).map((c) => c.trip_id).sort()).toEqual([TRIP, OTHER].sort());
    await store.deleteTrip(TRIP);
    expect((await store.getRetentionChoices()).map((c) => c.trip_id)).toEqual([OTHER]);
    await store.deleteAll();
    expect(await store.getRetentionChoices()).toEqual([]);
  });

  it('bindLegacyIdentity fills only NULL fields of the active row and never overwrites a known one (WP-OFFLINE-GAPS)', async () => {
    const at = NOW.toISOString();
    const legacy = { api_base_url: null, owner_id: null, server_instance_id: null };
    await store.putStaging({ trip_id: TRIP, package_id: 'p1', manifest_sealed: 'sealed' });
    expect(await store.bindLegacyIdentity(TRIP, 'p1', IDENTITY)).toBe(false); // staging rows are not bound
    await store.activate(TRIP, 'p1', at, legacy);
    expect(await store.bindLegacyIdentity(TRIP, 'other-package', IDENTITY)).toBe(false);
    expect(await store.bindLegacyIdentity(TRIP, 'p1', IDENTITY)).toBe(true);
    expect((await store.getPackages(TRIP))[0]).toMatchObject(IDENTITY);
    expect(await store.bindLegacyIdentity(TRIP, 'p1', IDENTITY)).toBe(false); // nothing NULL any more: no-op

    // another owner's known owner id is never overwritten, even with a NULL instance
    await store.putStaging({ trip_id: OTHER, package_id: 'p2', manifest_sealed: 'sealed' });
    await store.activate(OTHER, 'p2', at, { ...IDENTITY, owner_id: 'owner-b', server_instance_id: null });
    expect(await store.bindLegacyIdentity(OTHER, 'p2', IDENTITY)).toBe(false);
    expect((await store.getPackages(OTHER))[0]).toMatchObject({ ...IDENTITY, owner_id: 'owner-b', server_instance_id: null });
  });

  it('decisions need a copy, and are removed with the copy and with every copy', async () => {
    await store.putDecision(decision(TRIP));
    expect(await store.getDecisions()).toEqual([]);
    await downloadPackage(store, fakeIo('a', TRIP), TRIP);
    await downloadPackage(store, fakeIo('a', OTHER), OTHER);
    await store.putDecision(decision(TRIP));
    await store.putDecision({ ...decision(TRIP), server_instance_id: 'i2' }); // replaces
    await store.putDecision(decision(TRIP, 'k2'));
    await store.putDecision(decision(OTHER));
    expect((await store.getDecisions()).filter((d) => d.trip_id === TRIP)).toHaveLength(2);
    await store.deleteDecision(TRIP, 'k2');
    expect((await store.getDecisions()).map((d) => [d.trip_id, d.server_key, d.server_instance_id]).sort()).toEqual(
      [[OTHER, 'k1', null], [TRIP, 'k1', 'i2']].sort(),
    );
    await removeTrip(store, TRIP);
    expect((await store.getDecisions()).map((d) => d.trip_id)).toEqual([OTHER]);
    await store.deleteAll();
    expect(await store.getDecisions()).toEqual([]);
  });
});

describe('real SQLite store: no trip dates in clear (WP-OFFLINE-GAPS-FINAL metadata privacy)', () => {
  type Raw = { execAsync(s: string): Promise<void>; getAllAsync<T>(s: string): Promise<T[]> };
  const TRIP_DATES = /(2026-10-2[1-7]|2025-01-02)(?!T)/; // a bare date; download timestamps (…T08:00) are not trip dates

  function freshStore(): { fresh: PackageStore; open: () => Promise<Raw> } {
    let fresh!: PackageStore;
    let SQLite!: { openDatabaseAsync: (n: string) => Promise<Raw> };
    jest.isolateModules(() => {
      SQLite = require('expo-sqlite');
      (SQLite as unknown as { resetDatabases(): void }).resetDatabases();
      fresh = require('../offline/sqliteStore').sqliteStore;
    });
    return { fresh, open: () => SQLite.openDatabaseAsync('offline-packages.db') };
  }

  /** Every clear (not sealed) column of the packages table, as text. */
  async function clearColumns(raw: Raw): Promise<string> {
    const rows = await raw.getAllAsync<Record<string, unknown>>('SELECT * FROM offline_packages_v2');
    return JSON.stringify(rows.map(({ manifest_sealed: _sealed, ...clear }) => clear));
  }

  it('a downloaded copy keeps its end date only inside the sealed manifest', async () => {
    const { fresh, open } = freshStore();
    await downloadPackage(fresh, fakeIo(), TRIP);
    const raw = await open();
    const clear = await clearColumns(raw);
    expect(clear).toContain(TRIP); // the row is there
    expect(clear).not.toMatch(TRIP_DATES);
    // still readable, dates included, through the sealed manifest
    const r = await loadOfflineTrip(fresh, TRIP);
    expect(r.status === 'ok' && r.trip.itinerary.trip.end_date).toBe('2026-10-27');
  });

  it('a version-2 database is upgraded to version 3: clear end dates are blanked, every row and part survives', async () => {
    const { fresh, open } = freshStore();
    const old = await open();
    await old.execAsync(`
      CREATE TABLE offline_packages_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('staging', 'active')), manifest_sealed TEXT NOT NULL, trip_end_date TEXT NOT NULL,
        activated_at TEXT, last_checked_at TEXT, api_base_url TEXT, owner_id TEXT, server_instance_id TEXT, PRIMARY KEY (trip_id, package_id));
      CREATE TABLE offline_parts_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (trip_id, package_id, name));
      CREATE TABLE offline_keep_decisions (trip_id TEXT NOT NULL, server_key TEXT NOT NULL, server_instance_id TEXT, decided_at TEXT NOT NULL,
        PRIMARY KEY (trip_id, server_key));
      CREATE TABLE offline_retention_choices (trip_id TEXT PRIMARY KEY NOT NULL, package_id TEXT NOT NULL,
        choice TEXT NOT NULL CHECK (choice IN ('keep', 'later')), decided_at TEXT NOT NULL, remind_after TEXT NOT NULL);
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p-v2', 'active', 'sealed', '2025-01-02', '${NOW.toISOString()}', NULL,
        'https://api.synthetic.invalid', 'owner-1', 'instance-1');
      INSERT INTO offline_packages_v2 VALUES ('${OTHER}', 'p-legacy', 'active', 'sealed-legacy', '2026-10-27', NULL, NULL, NULL, NULL, NULL);
      INSERT INTO offline_parts_v2 VALUES ('${TRIP}', 'p-v2', 'itinerary', 'sealed-part');
      INSERT INTO offline_keep_decisions VALUES ('${TRIP}', 'k1', NULL, '${NOW.toISOString()}');
      INSERT INTO offline_retention_choices VALUES ('${TRIP}', 'p-v2', 'keep', '${NOW.toISOString()}', '2027-04-20T08:00:00.000Z');
      PRAGMA user_version = 2;`);
    const rows = await fresh.listAll();
    expect(rows.map((r) => [r.trip_id, r.package_id, r.state, r.manifest_sealed, r.api_base_url, r.owner_id, r.server_instance_id]).sort()).toEqual(
      [
        [TRIP, 'p-v2', 'active', 'sealed', IDENTITY.api_base_url, IDENTITY.owner_id, IDENTITY.server_instance_id],
        [OTHER, 'p-legacy', 'active', 'sealed-legacy', null, null, null], // legacy stays unknown (locked), not assigned
      ].sort(),
    );
    expect(await clearColumns(old)).not.toMatch(TRIP_DATES);
    expect(await fresh.getPart(TRIP, 'p-v2', 'itinerary')).toBe('sealed-part');
    expect(await fresh.getDecisions()).toHaveLength(1);
    expect(await fresh.getRetentionChoices()).toHaveLength(1);
    expect(await old.getAllAsync<{ user_version: number }>('PRAGMA user_version')).toEqual([{ user_version: 3 }]);
  });
});
