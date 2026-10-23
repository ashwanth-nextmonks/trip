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
    await store.putStaging({ trip_id: TRIP, package_id: 'p1', manifest_sealed: 'sealed', trip_end_date: '2026-10-27' });
    await store.putStaging({ trip_id: OTHER, package_id: 'p2', manifest_sealed: 'sealed', trip_end_date: '2026-10-27' });
    await Promise.all([store.activate(TRIP, 'p1', at), store.touch(OTHER, 'p2', at), store.deleteOrphans(), store.readActive(TRIP)]);
    expect((await store.readActive(TRIP))?.row.state).toBe('active');
    expect((await store.getPackages(OTHER))[0].last_checked_at).toBe(at);
  });

  it('a failed operation does not block the operations queued after it', async () => {
    const failing = store.activate(TRIP, 'missing', NOW.toISOString());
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

