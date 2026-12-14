/**
 * Privacy review M3 (WP-PROVIDERS-INTEGRATION): "Delete all my data" decided which offline copies were this
 * account's only AFTER DELETE /v1/me succeeded. A rejection, sign-out or account switch in that window left the erased
 * account's encrypted copies and keys on the device. Now the account's readable copies are snapshotted (trip id,
 * package ids, stored identity; nothing decrypted) BEFORE the request, and after a confirmed (2xx) erasure exactly
 * those copies are removed by stored identity, whoever is signed in by then. An unconfirmed erasure removes nothing.
 * Synthetic identities and data only. Jest simulation (in-memory store, mocked secure store): NOT device evidence.
 */
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { api, getAuthClient, setAuthClient } from '../api/client';
import { DevAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, getAccessContext, session } from '../auth/session';
import * as offline from '../offline';
import * as crypto from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { downloadPackage, listCopies, loadOfflineTrip } from '../offline/package';
import { resetPrompts } from '../offline/prompts';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs, setTestAccess, testBinding } from '../test-utils/session';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const BASE = testBinding().api_base_url;
const A = testBinding().owner_id;
const B = 'owner-b';
const THIRD = '5c4d3e2f-1a0b-4c9d-8e7f-6a5b4c3d2e1f';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) });
const pathOf = (url: unknown) => new URL(String(url)).pathname;

function memKv(): KeyValueStore {
  const map = new Map<string, string>();
  return { get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

type DeleteOutcome = 'ok' | 'network' | 'timeout' | '503' | '401';

/**
 * Verified as A through a real /v1/session answer (X-Dev-User echoed). DELETE /v1/me waits for `release()` and then
 * answers per `net.del`; GET /v1/trips answers per `net.trips` (an authoritative 401 locks the session).
 */
async function world() {
  const dev = new DevAuthClient(A, memKv());
  setAuthClient(dev);
  const net = { del: 'ok' as DeleteOutcome, trips: 'ok' as 'ok' | '401' };
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  mockFetch.mockImplementation(async (url: string, init: { method?: string; headers: Record<string, string> }) => {
    const p = pathOf(url);
    const method = init?.method ?? 'GET';
    if (p === '/v1/session') return reply({ owner_id: init.headers['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' });
    if (method === 'DELETE' && p === '/v1/me') {
      await gate;
      if (net.del === 'network') throw new TypeError('Network request failed');
      if (net.del === 'timeout') throw new Error('The request timed out');
      if (net.del === '503') return reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503);
      if (net.del === '401') return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
      return reply(null, 204);
    }
    if (method === 'GET' && p === '/v1/trips') {
      if (net.trips === '401') return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
      return reply([]);
    }
    // Status checks get a definite answer (kept), never a hang that leaves a timer running.
    if (p.endsWith('/status')) return reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503);
    return new Promise(() => {});
  });
  session.forceForTests('none', null);
  expect(await session.verify()).toBe('verified');
  return { dev, net, release };
}

const settle = async () => {
  for (let i = 0; i < 12; i++) await act(async () => {});
};
const keyStored = async (tripId: string) => (await SecureStore.getItemAsync(`offline-key-v2.${tripId}`)) !== null;
const stored = async (tripId: string) => (await mem.listAll()).some((r) => r.trip_id === tripId);

/** Confirms every dialog; records [title, message] of each alert. */
function confirmAll() {
  const alerts: [string, string][] = [];
  jest.spyOn(Alert, 'alert').mockImplementation((title, message, buttons) => {
    alerts.push([title, String(message)]);
    void buttons?.find((b) => b.style === 'destructive')?.onPress?.();
  });
  return alerts;
}
const deletedAlert = (alerts: [string, string][]) => alerts.find(([t]) => t === 'Data deleted from the server')?.[1];

async function pressDelete() {
  render(<TripListScreen />);
  await settle();
  fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
  await settle();
}

let originalClient: AuthClient;
beforeEach(async () => {
  originalClient = getAuthClient();
  mockFetch.mockReset();
  resetPrompts();
  await offline.removeAllOfflineData();
  await SecureStore.deleteItemAsync(BINDING_KEY);
});
afterEach(async () => {
  jest.restoreAllMocks();
  setAuthClient(originalClient);
  await offline.removeAllOfflineData();
  await SecureStore.deleteItemAsync(BINDING_KEY);
});

describe('M3: a confirmed erasure removes the snapshotted copies even if the session changed meanwhile', () => {
  it('rejection (/v1/session) lands while DELETE /v1/me is in flight: the copies, keys and decisions go; accurate message', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await downloadPackage(mem, fakeIo('a', OTHER), OTHER);
    await mem.putDecision({ trip_id: TRIP, server_key: 'k', server_instance_id: INSTANCE, decided_at: '2026-10-22T08:00:00.000Z' });
    const w = await world();
    const alerts = confirmAll();
    await pressDelete();
    mockFetch.mockImplementationOnce(async () => reply({ detail: { code: 'SESSION_REVOKED', message: 'x' } }, 403));
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    w.release();
    await settle();
    expect(getAccessContext().state).toBe('rejected'); // the 2xx restored nothing
    for (const t of [TRIP, OTHER]) {
      expect(await stored(t)).toBe(false);
      expect(await keyStored(t)).toBe(false);
    }
    expect(await mem.getDecisions()).toEqual([]);
    const msg = deletedAlert(alerts);
    expect(msg).toMatch(/were removed from this device/);
    expect(msg).not.toMatch(/stay locked|could not be removed/);
  });

  it('an authoritative 401 on ANOTHER request (session.reject) mid-delete: the erased account’s copy and key go', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    const alerts = confirmAll();
    await pressDelete();
    w.net.trips = '401';
    await act(async () => {
      await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 401 });
    });
    await settle();
    expect(getAccessContext().state).toBe('rejected');
    w.release();
    await settle();
    expect(await stored(TRIP)).toBe(false);
    expect(await keyStored(TRIP)).toBe(false);
    expect(deletedAlert(alerts)).toMatch(/were removed from this device/);
  });

  it('account switch to B mid-delete, B downloads the SAME trip id: B’s copy and key survive, A’s copies go', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // A
    await downloadPackage(mem, fakeIo('a', OTHER), OTHER); // A
    const legacyAndOther = async () => {
      await downloadPackage(mem, fakeIo('a', THIRD), THIRD);
      for (const r of mem.rows.values()) if (r.trip_id === THIRD) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    };
    await legacyAndOther(); // a legacy copy (unknown origin): never this account's to erase
    const w = await world();
    const alerts = confirmAll();
    await pressDelete();
    w.dev.selectUser(B);
    await act(async () => {
      expect(await session.signIn()).toBe('verified');
    });
    expect(getAccessContext().binding?.owner_id).toBe(B);
    // B removes the locked copy of TRIP and downloads the same trip (same content, hence the same package id).
    await offline.removeTripOffline(TRIP);
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const bRow = (await mem.listAll()).find((r) => r.trip_id === TRIP)!;
    expect(bRow.owner_id).toBe(B);
    w.release();
    await settle();
    expect(getAccessContext().binding?.owner_id).toBe(B);
    const copies = await listCopies(mem);
    expect(copies.find((c) => c.tripId === TRIP)?.kind).toBe('readable'); // B's copy untouched
    expect(await keyStored(TRIP)).toBe(true);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok'); // and still decryptable (key not destroyed)
    expect(await stored(OTHER)).toBe(false); // A's other copy and key are gone
    expect(await keyStored(OTHER)).toBe(false);
    expect(await stored(THIRD)).toBe(true); // the legacy copy stays, with its key
    expect(await keyStored(THIRD)).toBe(true);
    expect(deletedAlert(alerts)).toMatch(/were removed from this device/);
  });

  it('account switch to B mid-delete: B’s own copy of another trip survives, A’s copy goes', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // A
    await downloadAs(mem, fakeIo('b', OTHER, { server: { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
    const w = await world();
    confirmAll();
    await pressDelete();
    w.dev.selectUser(B);
    await act(async () => {
      expect(await session.signIn()).toBe('verified');
    });
    w.release();
    await settle();
    expect(await stored(TRIP)).toBe(false);
    expect(await keyStored(TRIP)).toBe(false);
    expect((await listCopies(mem)).find((c) => c.tripId === OTHER)?.kind).toBe('readable');
    expect(await keyStored(OTHER)).toBe(true);
  });

  it('sign-out mid-delete: A’s copies go (the erasure was confirmed) and the state stays signed_out', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    const alerts = confirmAll();
    await pressDelete();
    await act(async () => {
      await session.signOut();
    });
    expect(getAccessContext().state).toBe('signed_out');
    w.release();
    await settle();
    expect(getAccessContext().state).toBe('signed_out');
    expect(await stored(TRIP)).toBe(false);
    expect(await keyStored(TRIP)).toBe(false);
    expect(deletedAlert(alerts)).toMatch(/were removed from this device/);
  });

  it('a snapshotted copy whose removal fails (store throws) is reported as kept; no success claim', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await downloadPackage(mem, fakeIo('a', OTHER), OTHER);
    const w = await world();
    const alerts = confirmAll();
    await pressDelete();
    const real = mem.deleteTrip.bind(mem);
    jest.spyOn(mem, 'deleteTrip').mockImplementation(async (t) => {
      if (t === TRIP) throw new Error('database is locked');
      return real(t);
    });
    await act(async () => {
      await session.signOut();
    });
    w.release();
    await settle();
    expect(await stored(TRIP)).toBe(true); // the failure is real: the rows are still there
    expect(await stored(OTHER)).toBe(false);
    const msg = deletedAlert(alerts);
    expect(msg).toMatch(/could not be removed from this device/);
    expect(msg).not.toMatch(/were removed from this device/);
  });
});

describe('M3: an unconfirmed erasure removes nothing', () => {
  it.each(['network', 'timeout', '503', '401'] as const)('DELETE /v1/me fails (%s): copies and keys stay', async (mode) => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    confirmAll();
    w.net.del = mode;
    await pressDelete();
    w.release();
    await settle();
    expect(await stored(TRIP)).toBe(true);
    expect(await keyStored(TRIP)).toBe(true);
    expect(getAccessContext().state).toBe(mode === '401' ? 'rejected' : 'verified');
    if (mode !== '401') expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('rejection mid-delete and then the DELETE fails offline: nothing removed, the copy stays locked with its key', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    const alerts = confirmAll();
    w.net.del = 'network';
    await pressDelete();
    mockFetch.mockImplementationOnce(async () => reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401));
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    w.release();
    await settle();
    expect(await stored(TRIP)).toBe(true);
    expect(await keyStored(TRIP)).toBe(true);
    expect(deletedAlert(alerts)).toBeUndefined();
  });
});

describe('M3: snapshot and removal by stored identity (offline module)', () => {
  it('the snapshot lists only copies readable now; nothing is decrypted to take it or to remove', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await downloadAs(mem, fakeIo('a', OTHER, { server: { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
    await downloadPackage(mem, fakeIo('a', THIRD), THIRD);
    for (const r of mem.rows.values()) if (r.trip_id === THIRD) Object.assign(r, { owner_id: null });
    const open = jest.spyOn(crypto, 'open');
    const snap = await offline.snapshotAccountCopies();
    expect(snap.copies.map((c) => c.tripId)).toEqual([TRIP]);
    expect(snap.copies[0].identity).toEqual({ api_base_url: BASE, owner_id: A, server_instance_id: INSTANCE });
    setTestAccess('signed_out');
    const res = await offline.removeSnapshottedCopies(snap);
    expect(res).toEqual({ removed: [TRIP], kept: [] });
    expect(open).not.toHaveBeenCalled();
    expect(await stored(TRIP)).toBe(false);
    expect(await stored(OTHER)).toBe(true);
    expect(await stored(THIRD)).toBe(true);
  });

  it('a copy of the same identity that now holds another package is not removed and is reported as kept', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const snap = await offline.snapshotAccountCopies();
    await downloadPackage(mem, fakeIo('b', TRIP), TRIP); // refreshed meanwhile: another package id
    const res = await offline.removeSnapshottedCopies(snap);
    expect(res).toEqual({ removed: [], kept: [TRIP] });
    expect(await stored(TRIP)).toBe(true);
    expect(await keyStored(TRIP)).toBe(true);
  });

  it('a copy busy with another operation is reported as kept', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const snap = await offline.snapshotAccountCopies();
    const io = fakeIo('b', TRIP);
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    io.onPart = () => gate;
    const dl = downloadPackage(mem, io, TRIP);
    try {
      expect(await offline.removeSnapshottedCopies(snap)).toEqual({ removed: [], kept: [TRIP] });
    } finally {
      release();
      await dl.catch(() => undefined);
    }
  });
});
