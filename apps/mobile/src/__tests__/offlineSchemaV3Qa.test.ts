/**
 * Independent QA (WP-OFFLINE-GAPS-FINAL, scratch file): schema v3 migration of the REAL sqliteStore against a real
 * SQLite engine (sql.js through test-utils/sqljsExpo). Jest simulation only, not device evidence.
 *
 * Checked: v0 / v1 / v2 databases with staging + active rows, legacy NULL identities, keep decisions and retention
 * choices; interrupted migrations; reopening; a crash before the version bump; seeded random databases (property);
 * no old end-date bytes left in the database image; the end date still reaches retention advice through the sealed
 * manifest. One test documents a known gap (downgrade / re-upgrade) by asserting the current behaviour.
 */
import { listCopies, downloadPackage, loadOfflineTrip } from '../offline/package';
import { destroyKey } from '../offline/crypto';
import { retentionAdvice } from '../offline/retention';
import type { PackageStore } from '../offline/types';
import { NOW, OTHER, TRIP, fakeIo } from '../test-utils/offline';

/* eslint-disable @typescript-eslint/no-require-imports -- per-test module isolation needs require() */
jest.unmock('../offline/sqliteStore');
jest.mock('expo-sqlite', () => require('../test-utils/sqljsExpo'));
// Record every sql.js Database so a test can read the raw database image (freed cells included).
jest.mock('sql.js', () => {
  const actual = jest.requireActual('sql.js');
  return async (...args: unknown[]) => {
    const SQL = await actual(...args);
    if (!SQL.__qaPatched) {
      const Orig = SQL.Database;
      SQL.Database = class extends Orig {
        constructor(...a: unknown[]) {
          super(...a);
          ((globalThis as unknown as { __qaDbs: unknown[] }).__qaDbs ??= []).push(this);
        }
      };
      SQL.__qaPatched = true;
    }
    return SQL;
  };
});

type Raw = { execAsync(s: string): Promise<void>; getAllAsync<T>(s: string): Promise<T[]> };
type SQLiteMod = { openDatabaseAsync: (n: string) => Promise<Raw>; resetDatabases(): void };
type Row = Record<string, string | null>;
const DB = 'offline-packages.db';
const ID = { api_base_url: 'https://api.synthetic.invalid', owner_id: 'owner-1', server_instance_id: 'instance-1' };
const AT = NOW.toISOString();
const qaDbs = () => (globalThis as unknown as { __qaDbs?: { export(): Uint8Array }[] }).__qaDbs ?? [];

/** A fresh engine + store sharing one registry (the store opens lazily, so the test can lay down an old DB first). */
function world(): { SQLite: SQLiteMod; store: PackageStore } {
  let SQLite!: SQLiteMod;
  let store!: PackageStore;
  jest.isolateModules(() => {
    SQLite = require('expo-sqlite');
    SQLite.resetDatabases();
    store = require('../offline/sqliteStore').sqliteStore;
  });
  return { SQLite, store };
}

/** A second store module (as after an app restart) on the SAME engine and database file. */
function reopen(SQLite: SQLiteMod): PackageStore {
  let store!: PackageStore;
  jest.doMock('expo-sqlite', () => SQLite);
  jest.isolateModules(() => {
    store = require('../offline/sqliteStore').sqliteStore;
  });
  jest.doMock('expo-sqlite', () => require('../test-utils/sqljsExpo'));
  return store;
}

const PKGS_V0 = `CREATE TABLE offline_packages_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('staging', 'active')), manifest_sealed TEXT NOT NULL, trip_end_date TEXT NOT NULL,
  activated_at TEXT, last_checked_at TEXT, PRIMARY KEY (trip_id, package_id));
  CREATE UNIQUE INDEX one_active_package_v2 ON offline_packages_v2 (trip_id) WHERE state = 'active';`;
const PKGS_V1 = PKGS_V0.replace('last_checked_at TEXT,', 'last_checked_at TEXT, api_base_url TEXT, owner_id TEXT, server_instance_id TEXT,');
const PARTS = `CREATE TABLE offline_parts_v2 (trip_id TEXT NOT NULL, package_id TEXT NOT NULL, name TEXT NOT NULL, payload TEXT NOT NULL,
  PRIMARY KEY (trip_id, package_id, name),
  FOREIGN KEY (trip_id, package_id) REFERENCES offline_packages_v2 (trip_id, package_id) ON DELETE CASCADE);`;
const DECISIONS = `CREATE TABLE offline_keep_decisions (trip_id TEXT NOT NULL, server_key TEXT NOT NULL, server_instance_id TEXT,
  decided_at TEXT NOT NULL, PRIMARY KEY (trip_id, server_key));`;
const RETENTION = `CREATE TABLE offline_retention_choices (trip_id TEXT PRIMARY KEY NOT NULL, package_id TEXT NOT NULL,
  choice TEXT NOT NULL CHECK (choice IN ('keep', 'later')), decided_at TEXT NOT NULL, remind_after TEXT NOT NULL);`;

const q = (v: string | null) => (v === null ? 'NULL' : `'${v}'`);
const tableRows = async (raw: Raw, t: string) => raw.getAllAsync<Row>(`SELECT * FROM ${t} ORDER BY 1, 2`);
const version = async (raw: Raw) => (await raw.getAllAsync<{ user_version: number }>('PRAGMA user_version'))[0].user_version;

afterEach(async () => {
  await destroyKey(TRIP);
  await destroyKey(OTHER);
});

describe('QA: schema v3 from every older version keeps everything except the clear end date', () => {
  it('v0 (no identity columns): staging + active rows, parts and a decision survive; identities stay NULL', async () => {
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`${PKGS_V0}${PARTS}${DECISIONS}
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p-act', 'active', 'm-act', '2026-10-27', '${AT}', '${AT}');
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p-stg', 'staging', 'm-stg', '2026-10-27', NULL, NULL);
      INSERT INTO offline_parts_v2 VALUES ('${TRIP}', 'p-act', 'itinerary', 'i'), ('${TRIP}', 'p-act', 'places', 'pl'),
        ('${TRIP}', 'p-act', 'bookings', 'b'), ('${TRIP}', 'p-stg', 'itinerary', 'i2');
      INSERT INTO offline_keep_decisions VALUES ('${TRIP}', 'k1', NULL, '${AT}');`);
    const rows = await store.listAll();
    expect(rows).toHaveLength(2);
    for (const r of rows) {
      expect(r).toMatchObject({ api_base_url: null, owner_id: null, server_instance_id: null });
      expect((r as unknown as Row).trip_end_date).toBe('');
    }
    expect(rows.map((r) => [r.package_id, r.state, r.manifest_sealed, r.activated_at, r.last_checked_at]).sort()).toEqual(
      [['p-act', 'active', 'm-act', AT, AT], ['p-stg', 'staging', 'm-stg', null, null]].sort(),
    );
    expect(await tableRows(raw, 'offline_parts_v2')).toHaveLength(4);
    expect(await store.getDecisions()).toEqual([{ trip_id: TRIP, server_key: 'k1', server_instance_id: null, decided_at: AT }]);
    expect(await store.getRetentionChoices()).toEqual([]); // table created by v2 step
    expect(await version(raw)).toBe(3);
  });

  it('v1: mixed known and legacy identities are not touched; staging rows are blanked too', async () => {
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`${PKGS_V1}${PARTS}${DECISIONS}
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p1', 'active', 'm1', '2026-10-27', '${AT}', NULL, ${q(ID.api_base_url)}, ${q(ID.owner_id)}, ${q(ID.server_instance_id)});
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p2', 'staging', 'm2', '2026-10-27', NULL, NULL, NULL, NULL, NULL);
      INSERT INTO offline_packages_v2 VALUES ('${OTHER}', 'p3', 'active', 'm3', '2026-10-21', '${AT}', NULL, ${q(ID.api_base_url)}, 'owner-1', NULL);
      INSERT INTO offline_parts_v2 VALUES ('${TRIP}', 'p1', 'itinerary', 'x'), ('${OTHER}', 'p3', 'itinerary', 'y');
      INSERT INTO offline_keep_decisions VALUES ('${TRIP}', 'k1', 'instance-1', '${AT}'), ('${OTHER}', 'k2', NULL, '${AT}');
      PRAGMA user_version = 1;`);
    const before = (await tableRows(raw, 'offline_packages_v2')).map(({ trip_end_date: _e, ...r }) => r);
    await store.listAll(); // triggers open + migrate
    const after = await tableRows(raw, 'offline_packages_v2');
    expect(after.map(({ trip_end_date: _e, ...r }) => r)).toEqual(before);
    expect(after.every((r) => r.trip_end_date === '')).toBe(true);
    expect(await tableRows(raw, 'offline_parts_v2')).toHaveLength(2);
    expect(await store.getDecisions()).toHaveLength(2);
    expect(await version(raw)).toBe(3);
  });

  it('v2: retention choices and decisions survive byte-for-byte', async () => {
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`${PKGS_V1}${PARTS}${DECISIONS}${RETENTION}
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p1', 'active', 'm1', '2025-01-02', '${AT}', '${AT}', ${q(ID.api_base_url)}, ${q(ID.owner_id)}, ${q(ID.server_instance_id)});
      INSERT INTO offline_packages_v2 VALUES ('${OTHER}', 'p2', 'active', 'm2', '2025-01-03', '${AT}', NULL, NULL, NULL, NULL);
      INSERT INTO offline_retention_choices VALUES ('${TRIP}', 'p1', 'keep', '${AT}', '2027-04-20T08:00:00.000Z'),
        ('${OTHER}', 'p2', 'later', '${AT}', '2026-11-21T08:00:00.000Z');
      INSERT INTO offline_keep_decisions VALUES ('${TRIP}', 'k1', NULL, '${AT}');
      PRAGMA user_version = 2;`);
    const choices = await tableRows(raw, 'offline_retention_choices');
    const decisions = await tableRows(raw, 'offline_keep_decisions');
    expect((await store.listAll()).map((r) => [r.package_id, r.owner_id])).toEqual([['p1', 'owner-1'], ['p2', null]]);
    expect(await tableRows(raw, 'offline_retention_choices')).toEqual(choices);
    expect(await tableRows(raw, 'offline_keep_decisions')).toEqual(decisions);
    expect((await tableRows(raw, 'offline_packages_v2')).map((r) => r.trip_end_date)).toEqual(['', '']);
  });
});

describe('QA: interrupted migrations and reopening', () => {
  it('a v0 database whose ALTER step stopped after one column completes on the next open', async () => {
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`${PKGS_V0}
      ALTER TABLE offline_packages_v2 ADD COLUMN api_base_url TEXT;
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p1', 'active', 'm1', '2026-10-27', '${AT}', NULL, NULL);`);
    const [row] = await store.listAll();
    expect(row).toMatchObject({ package_id: 'p1', api_base_url: null, owner_id: null, server_instance_id: null });
    expect(await version(raw)).toBe(3);
  });

  it('a v2 database whose UPDATE ran but whose version was not bumped re-runs harmlessly', async () => {
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`${PKGS_V1}${PARTS}${DECISIONS}${RETENTION}
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p1', 'active', 'm1', '', '${AT}', NULL, ${q(ID.api_base_url)}, ${q(ID.owner_id)}, ${q(ID.server_instance_id)});
      INSERT INTO offline_packages_v2 VALUES ('${OTHER}', 'p2', 'active', 'm2', '2026-10-27', '${AT}', NULL, NULL, NULL, NULL);
      INSERT INTO offline_retention_choices VALUES ('${TRIP}', 'p1', 'keep', '${AT}', '2027-04-20T08:00:00.000Z');
      PRAGMA user_version = 2;`);
    expect(await store.listAll()).toHaveLength(2);
    expect((await tableRows(raw, 'offline_packages_v2')).map((r) => r.trip_end_date)).toEqual(['', '']);
    expect(await store.getRetentionChoices()).toHaveLength(1);
    expect(await version(raw)).toBe(3);
  });

  it('a crash before the version bump fails that open only; the retry completes with nothing lost', async () => {
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`${PKGS_V1}${PARTS}${DECISIONS}
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p1', 'active', 'm1', '2026-10-27', '${AT}', NULL, ${q(ID.api_base_url)}, ${q(ID.owner_id)}, ${q(ID.server_instance_id)});
      INSERT INTO offline_parts_v2 VALUES ('${TRIP}', 'p1', 'itinerary', 'x');
      INSERT INTO offline_keep_decisions VALUES ('${TRIP}', 'k1', NULL, '${AT}');
      PRAGMA user_version = 1;`);
    const orig = SQLite.openDatabaseAsync.bind(SQLite);
    let crash = true;
    const spy = jest.spyOn(SQLite, 'openDatabaseAsync').mockImplementation(async (n: string) => {
      const d = await orig(n);
      const exec = d.execAsync.bind(d);
      d.execAsync = async (s: string) => {
        if (crash && /PRAGMA user_version = 3/.test(s)) {
          crash = false;
          throw new Error('simulated crash before the version bump');
        }
        return exec(s);
      };
      return d;
    });
    await expect(store.listAll()).rejects.toThrow('simulated crash');
    expect(await version(raw)).toBe(1); // not bumped
    const rows = await store.listAll(); // retried open (dbPromise was reset)
    spy.mockRestore();
    expect(rows).toEqual([expect.objectContaining({ package_id: 'p1', ...ID })]);
    expect(await store.getPart(TRIP, 'p1', 'itinerary')).toBe('x');
    expect(await store.getDecisions()).toHaveLength(1);
    expect(await version(raw)).toBe(3);
    expect((await tableRows(raw, 'offline_packages_v2'))[0].trip_end_date).toBe('');
  });

  it('opening the same database twice (restart) changes nothing and leaves the copy readable', async () => {
    const { SQLite, store } = world();
    await downloadPackage(store, fakeIo(), TRIP);
    const raw = await SQLite.openDatabaseAsync(DB);
    const snap = async () => [
      await tableRows(raw, 'offline_packages_v2'), await tableRows(raw, 'offline_parts_v2'),
      await tableRows(raw, 'offline_keep_decisions'), await tableRows(raw, 'offline_retention_choices'), await version(raw),
    ];
    const first = await snap();
    const again = reopen(SQLite);
    expect((await loadOfflineTrip(again, TRIP)).status).toBe('ok');
    const third = reopen(SQLite);
    await Promise.all([third.listAll(), third.getDecisions(), third.getRetentionChoices()]);
    expect(await snap()).toEqual(first);
  });
});

describe('QA: the end date still works, only from the sealed manifest', () => {
  it('a v2 copy whose trip ended long ago still gets retention advice after the upgrade blanks the column', async () => {
    const { SQLite, store } = world();
    const io = fakeIo();
    io.current.manifest.trip_end_date = '2025-01-02';
    await downloadPackage(store, io, TRIP);
    const raw = await SQLite.openDatabaseAsync(DB);
    // Turn it back into what a version-2 build stored: the date in clear, version 2.
    await raw.execAsync(`UPDATE offline_packages_v2 SET trip_end_date = '2025-01-02'; PRAGMA user_version = 2;`);
    const upgraded = reopen(SQLite);
    const views = await listCopies(upgraded);
    expect((await tableRows(raw, 'offline_packages_v2'))[0].trip_end_date).toBe('');
    expect(views).toEqual([expect.objectContaining({ kind: 'readable', tripId: TRIP, endDate: '2025-01-02' })]);
    expect(retentionAdvice(views, await upgraded.getRetentionChoices(), NOW)).toEqual([
      expect.objectContaining({ tripId: TRIP, endDate: '2025-01-02' }),
    ]);
  });

  it('the database image holds no old end-date bytes after the upgrade (secure_delete on the UPDATE)', async () => {
    const before = qaDbs().length;
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    const created = qaDbs().slice(before);
    await raw.execAsync(`${PKGS_V1}${PARTS}${DECISIONS}
      INSERT INTO offline_packages_v2 VALUES ('${TRIP}', 'p1', 'active', 'm1', '1999-12-31', '${AT}', NULL, NULL, NULL, NULL);
      INSERT INTO offline_packages_v2 VALUES ('${OTHER}', 'p2', 'staging', 'm2', '1999-12-30', NULL, NULL, NULL, NULL, NULL);
      PRAGMA user_version = 1;`);
    const image = () => Buffer.from(created[0].export()).toString('latin1');
    expect(image()).toContain('1999-12-31'); // control: the needle is visible before
    await store.listAll();
    const after = image();
    expect(after).not.toContain('1999-12-31');
    expect(after).not.toContain('1999-12-30');
  });

  it('a row written with a date at user_version 3 (an older build installed over v3) is blanked on the next open', async () => {
    // E.g. an older (v2) build installed over v3 (sideload/downgrade) writes trip_end_date and leaves user_version 3.
    const { SQLite, store } = world();
    await store.listAll(); // create at v3
    const raw = await SQLite.openDatabaseAsync(DB);
    await raw.execAsync(`INSERT INTO offline_packages_v2 (trip_id, package_id, state, manifest_sealed, trip_end_date)
      VALUES ('${TRIP}', 'p1', 'staging', 'm', '2026-10-27');`);
    await reopen(SQLite).listAll();
    expect((await tableRows(raw, 'offline_packages_v2'))[0].trip_end_date).toBe('');
  });
});

describe('QA property: seeded random v0/v1/v2 databases', () => {
  function rng(seed: number) {
    let s = seed >>> 0;
    return () => ((s = (Math.imul(s, 1664525) + 1013904223) >>> 0) / 2 ** 32);
  }

  it.each([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])('seed %i: only trip_end_date changes, and it becomes empty', async (seed) => {
    const r = rng(seed);
    const pick = <T,>(xs: readonly T[]) => xs[Math.floor(r() * xs.length)];
    const from = pick([0, 1, 2] as const);
    const { SQLite, store } = world();
    const raw = await SQLite.openDatabaseAsync(DB);
    let sql = (from === 0 ? PKGS_V0 : PKGS_V1) + PARTS + DECISIONS + (from === 2 ? RETENTION : '');
    const trips = Array.from({ length: 1 + Math.floor(r() * 4) }, (_, i) => `trip-${seed}-${i}`);
    for (const t of trips) {
      const states = pick([['active'], ['staging'], ['active', 'staging'], ['active', 'staging', 'staging']] as const);
      states.forEach((st, i) => {
        const pkg = `${t}-p${i}`;
        const end = pick(['2026-10-27', '2025-01-02', '', '2026-10-21']);
        const id = from === 0 ? [] : [pick([ID.api_base_url, null]), pick([ID.owner_id, 'owner-2', null]), pick([ID.server_instance_id, null])];
        const cols = [t, pkg, st, `m-${pkg}`, end, st === 'active' ? AT : null, pick([AT, null]), ...id];
        sql += `INSERT INTO offline_packages_v2 VALUES (${cols.map(q).join(', ')});`;
        for (const part of ['itinerary', 'places', 'bookings'].slice(0, Math.floor(r() * 4))) {
          sql += `INSERT INTO offline_parts_v2 VALUES ('${t}', '${pkg}', '${part}', 'payload-${pkg}-${part}');`;
        }
        if (from === 2 && st === 'active' && r() < 0.5) {
          sql += `INSERT INTO offline_retention_choices VALUES ('${t}', '${pkg}', '${pick(['keep', 'later'])}', '${AT}', '2027-01-01T00:00:00.000Z');`;
        }
      });
      if (r() < 0.5) sql += `INSERT INTO offline_keep_decisions VALUES ('${t}', 'k-${t}', ${q(pick(['instance-1', null]))}, '${AT}');`;
    }
    sql += `PRAGMA user_version = ${from};`;
    await raw.execAsync(sql);
    const strip = (rows: Row[]) => rows.map(({ trip_end_date: _e, ...x }) => x);
    const before = {
      pkgs: await tableRows(raw, 'offline_packages_v2'),
      parts: await tableRows(raw, 'offline_parts_v2'),
      decisions: await tableRows(raw, 'offline_keep_decisions'),
      retention: from === 2 ? await tableRows(raw, 'offline_retention_choices') : [],
    };
    await store.listAll();
    await reopen(SQLite).listAll(); // and a second open on top
    const pkgs = await tableRows(raw, 'offline_packages_v2');
    const fill = (rows: Row[]) =>
      from === 0 ? rows.map((x) => ({ ...x, api_base_url: null, owner_id: null, server_instance_id: null })) : rows;
    expect(strip(pkgs)).toEqual(strip(fill(before.pkgs)));
    expect(pkgs.every((x) => x.trip_end_date === '')).toBe(true);
    expect(await tableRows(raw, 'offline_parts_v2')).toEqual(before.parts);
    expect(await tableRows(raw, 'offline_keep_decisions')).toEqual(before.decisions);
    expect(await tableRows(raw, 'offline_retention_choices')).toEqual(before.retention);
    expect(await version(raw)).toBe(3);
  });
});
