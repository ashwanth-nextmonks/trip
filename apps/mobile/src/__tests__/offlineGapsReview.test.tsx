/**
 * Reproducers for the independent review of WP-OFFLINE-GAPS (H1, M-403, M-rejected-autounlock, M-delete-all,
 * M-inflight-download and the LOW findings). Each test was run red on the code before its fix.
 * Synthetic identities and data only. Jest simulation (in-memory store, mocked secure store): NOT device evidence.
 */
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { AUTH_REJECTION_CODES, ApiError, OfflineError, api, getAuthClient, getTripStatus, setAuthClient } from '../api/client';
import { DEV_SIGNED_OUT_KEY, DEV_USER_KEY, DevAuthClient, secureKeyValueStore, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, createSession, getAccessContext, session, type SessionDeps } from '../auth/session';
import * as offline from '../offline';
import { decideAccess } from '../offline/access';
import * as crypto from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { copyFor, downloadPackage, listCopies, loadOfflineTrip, recoverLegacyPackage } from '../offline/package';
import { getPrompts, resetPrompts } from '../offline/prompts';
import { sizeText } from '../components/LockedCopyCard';
import { OfflineTripScreen } from '../screens/OfflineTripScreen';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs, setTestAccess, testBinding } from '../test-utils/session';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const BASE = testBinding().api_base_url;
const A = testBinding().owner_id; // 'dev-traveler'
const B = 'owner-b';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) });
const pathOf = (url: unknown) => new URL(String(url)).pathname;

function memKv(): KeyValueStore & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return { map, get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

type Net = 'online' | 'offline' | '5xx' | 'malformed';

/**
 * The app-wide session with a real DevAuthClient and a fake development server that echoes X-Dev-User on
 * GET /v1/session (as AUTH_MODE=dev does). Starts verified as A through a REAL /v1/session answer.
 */
async function liveDevWorld() {
  const kv = memKv();
  const dev = new DevAuthClient(A, kv);
  setAuthClient(dev);
  const net = { mode: 'online' as Net };
  const sent: Record<string, string>[] = [];
  mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
    sent.push(init.headers);
    if (net.mode === 'offline') throw new TypeError('Network request failed');
    if (pathOf(url) === '/v1/session') {
      if (net.mode === '5xx') return reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503);
      if (net.mode === 'malformed') return reply({ owner_id: 7 });
      const u = init.headers['X-Dev-User'];
      if (!u) return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
      return reply({ owner_id: u, server_instance_id: INSTANCE, auth_mode: 'dev' });
    }
    return new Promise(() => {});
  });
  session.forceForTests('none', null);
  expect(await session.verify()).toBe('verified');
  expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: A } });
  /** A cold start of the app: fresh AuthClient and session over the same secure storage, offline. */
  const coldStart = () => {
    const cdev = new DevAuthClient(A, kv);
    const deps: SessionDeps = {
      apiBaseUrl: BASE,
      store: secureKeyValueStore,
      authClient: () => cdev,
      fetchIdentity: async () => {
        throw new TypeError('Network request failed');
      },
      now: () => new Date(),
      timeoutMs: 1_000,
    };
    return createSession(deps);
  };
  return { kv, dev, net, sent, coldStart };
}

/** A copy of TRIP saved as A (the default verified test identity) and one of OTHER saved as B. */
async function seedAandB() {
  await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
  await downloadAs(mem, fakeIo('a', OTHER, { server: { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
}

let originalClient: AuthClient;
beforeEach(async () => {
  originalClient = getAuthClient();
  mockFetch.mockReset();
  mockFetch.mockImplementation(() => new Promise(() => {}));
  resetPrompts();
  await offline.removeAllOfflineData();
  await SecureStore.deleteItemAsync(BINDING_KEY);
});
afterEach(async () => {
  jest.restoreAllMocks();
  setAuthClient(originalClient);
  setTestAccess('verified');
  await offline.removeAllOfflineData();
  await SecureStore.deleteItemAsync(BINDING_KEY);
});

describe('H1: switching the development user locks the previous owner before the credential changes', () => {
  it('switch to B while offline: A locks synchronously, the request headers already send B, and A stays locked', async () => {
    await seedAandB();
    const w = await liveDevWorld();
    const g = getAccessContext().generation;
    w.net.mode = 'offline';
    w.dev.selectUser(B);
    const p = session.signIn();
    expect(getAccessContext()).toMatchObject({ state: 'none', binding: null }); // synchronous, before any await
    expect(getAccessContext().generation).toBeGreaterThan(g);
    expect(await p).toBe('unreachable');
    expect(await w.dev.headers()).toEqual({ 'X-Dev-User': B });
    const open = jest.spyOn(crypto, 'open');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect((await loadOfflineTrip(mem, OTHER)).status).toBe('locked');
    expect((await listCopies(mem)).map((c) => c.kind)).toEqual(['locked', 'locked']);
    expect(open).not.toHaveBeenCalled();
    expect(await SecureStore.getItemAsync(BINDING_KEY)).toBeNull(); // the binding was made unusable
  });

  it('a cold start after the offline switch stays locked (binding gone, B persisted)', async () => {
    await seedAandB();
    const w = await liveDevWorld();
    w.net.mode = 'offline';
    w.dev.selectUser(B);
    expect(await session.signIn()).toBe('unreachable');
    expect(w.kv.map.get(DEV_USER_KEY)).toBe(B);
    const cold = w.coldStart();
    expect(await cold.boot()).toBe('none');
    expect((await loadOfflineTrip(mem, TRIP, cold.getAccessContext())).status).toBe('locked');
  });

  it.each(['5xx', 'malformed'] as const)('switch while /v1/session answers %s: locked, A not readable', async (mode) => {
    await seedAandB();
    const w = await liveDevWorld();
    w.net.mode = mode;
    w.dev.selectUser(B);
    expect(await session.signIn()).toBe('error');
    expect(getAccessContext()).toMatchObject({ state: 'none', binding: null });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect(await w.coldStart().boot()).toBe('none');
  });

  it('then online: verify as B gives the B namespace (A locked); switching back to A online unlocks A', async () => {
    await seedAandB();
    const w = await liveDevWorld();
    w.net.mode = 'offline';
    w.dev.selectUser(B);
    expect(await session.signIn()).toBe('unreachable');
    w.net.mode = 'online';
    expect(await session.verify()).toBe('verified');
    expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: B } });
    expect((await loadOfflineTrip(mem, OTHER)).status).toBe('ok');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    w.dev.selectUser(A);
    expect(await session.signIn()).toBe('verified');
    expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: A } });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
    expect((await loadOfflineTrip(mem, OTHER)).status).toBe('locked');
  });

  it('F: re-signing in as the SAME owner from offline_trusted while offline keeps A readable (no lock, no remount)', async () => {
    await seedAandB();
    const w = await liveDevWorld();
    session.markExpired();
    const g = getAccessContext().generation;
    w.net.mode = 'offline';
    expect(await session.signIn()).toBe('unreachable');
    expect(getAccessContext()).toMatchObject({ state: 'offline_trusted', binding: { owner_id: A }, generation: g });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('a download started in the switch window is refused and writes nothing', async () => {
    const w = await liveDevWorld();
    w.net.mode = 'offline';
    w.dev.selectUser(B);
    const p = session.signIn();
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    await p;
    expect(await mem.listAll()).toEqual([]);
  });

  it('legacy recovery in the switch window is refused and binds nothing', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    for (const r of mem.rows.values()) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    const w = await liveDevWorld();
    w.net.mode = 'offline';
    w.dev.selectUser(B);
    const p = session.signIn();
    const manifest = jest.fn(async () => fakeIo('a', TRIP).current.manifest);
    expect(await recoverLegacyPackage(mem, TRIP, manifest)).toEqual({ status: 'not_recovered', reason: 'not_verified' });
    await p;
    expect(manifest).not.toHaveBeenCalled();
    expect([...mem.rows.values()].every((r) => r.owner_id === null)).toBe(true);
  });

  it('defence in depth: the credential changed under a verified session (AuthClient switched directly) -> download refused, nothing written', async () => {
    const w = await liveDevWorld();
    w.dev.selectUser(B);
    await w.dev.signIn(); // bypasses session.signIn()
    // Review round 2 (H-R1 c): the session itself is no longer readable once the credential differs (was: still
    // `verified` as A, with only downloads refused).
    expect(getAccessContext()).toMatchObject({ state: 'none', binding: null });
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(await mem.listAll()).toEqual([]);
  });

  it('defence in depth: legacy recovery with a credential that is not the verified one binds nothing', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    for (const r of mem.rows.values()) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    const w = await liveDevWorld();
    w.dev.selectUser(B);
    await w.dev.signIn();
    const manifest = jest.fn(async () => fakeIo('a', TRIP).current.manifest);
    const res = await recoverLegacyPackage(mem, TRIP, manifest);
    // Review round 2 (H-R1 c): the session locks as soon as the credential differs, so recovery stops at its first
    // check (was: 'identity_changed', reached only at the credential check).
    expect(res).toEqual({ status: 'not_recovered', reason: 'not_verified' });
    expect(manifest).not.toHaveBeenCalled();
    expect([...mem.rows.values()].every((r) => r.owner_id === null)).toBe(true);
  });

  it('binding delete fails: it is marked rejected before B is persisted; delete AND mark fail: sign-in stops, B never persisted', async () => {
    const mk = () => {
      const kv = memKv();
      const store = memKv() as ReturnType<typeof memKv> & { failDel: boolean; failSet: boolean };
      const base = { ...store };
      store.failDel = false;
      store.failSet = false;
      store.del = async (k) => {
        if (store.failDel) throw new Error('keystore unavailable');
        return base.del(k);
      };
      store.set = async (k, v) => {
        if (store.failSet) throw new Error('keystore unavailable');
        return base.set(k, v);
      };
      const dev = new DevAuthClient(A, kv);
      let online = true;
      const s = createSession({
        apiBaseUrl: BASE, store, authClient: () => dev,
        fetchIdentity: async () => {
          if (!online) throw new OfflineError('offline');
          return { owner_id: (await dev.headers())['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' };
        },
        now: () => new Date(), timeoutMs: 1_000,
      });
      return { kv, store, dev, s, offline: () => void (online = false) };
    };
    const one = mk();
    expect(await one.s.verify()).toBe('verified');
    one.offline();
    one.store.failDel = true;
    one.dev.selectUser(B);
    expect(await one.s.signIn()).toBe('unreachable');
    expect(JSON.parse(one.store.map.get(BINDING_KEY)!)).toMatchObject({ owner_id: A, status: 'rejected' });
    expect(one.kv.map.get(DEV_USER_KEY)).toBe(B);

    const two = mk();
    expect(await two.s.verify()).toBe('verified');
    two.offline();
    two.store.failDel = true;
    two.store.failSet = true;
    two.dev.selectUser(B);
    await expect(two.s.signIn()).rejects.toThrow('keystore unavailable');
    expect(two.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    expect(two.kv.map.get(DEV_USER_KEY)).not.toBe(B); // the credential was never switched
    expect(await two.dev.headers()).toEqual({ 'X-Dev-User': A });
  });

  it('boot never restores a binding whose owner differs from the persisted development user (fail closed)', async () => {
    const kv = memKv();
    kv.map.set(DEV_USER_KEY, B);
    const store = memKv();
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ owner_id: A })));
    const dev = new DevAuthClient(A, kv);
    const s = createSession({
      apiBaseUrl: BASE, store, authClient: () => dev,
      fetchIdentity: async () => { throw new TypeError('offline'); },
      now: () => new Date(), timeoutMs: 1_000,
    });
    expect(await s.boot()).toBe('none');
  });
});

describe('M-403: only 401, or a 403 with an allowlisted auth-rejection code, rejects the session', () => {
  const err403 = (code: string) => reply({ detail: { code, message: 'x' } }, 403);
  function currentClient(): AuthClient & { onUnauthorized: jest.Mock } {
    return {
      kind: 'dev',
      headers: async () => ({ 'X-Dev-User': A }),
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: jest.fn(async () => undefined),
    };
  }

  it.each(['CONSENT_REQUIRED', 'CURATION_FORBIDDEN', 'FORBIDDEN'])('api client: 403 %s for the current credential does not lock or clear it', async (code) => {
    const c = currentClient();
    setAuthClient(c);
    mockFetch.mockResolvedValue(err403(code));
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 403, code });
    expect(c.onUnauthorized).not.toHaveBeenCalled();
    expect(getAccessContext().state).toBe('verified');
  });

  it('the allowlist is exactly the documented contract (ADR 0004)', () => {
    expect([...AUTH_REJECTION_CODES]).toEqual(['UNAUTHENTICATED', 'SESSION_REVOKED', 'ACCOUNT_DISABLED']);
  });

  it.each(AUTH_REJECTION_CODES)('api client: 403 %s (allowlisted) locks', async (code) => {
    const c = currentClient();
    setAuthClient(c);
    mockFetch.mockResolvedValue(err403(code));
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 403 });
    expect(c.onUnauthorized).toHaveBeenCalled();
    expect(getAccessContext().state).toBe('rejected');
  });

  it('api client: 401 locks whatever its code', async () => {
    setAuthClient(currentClient());
    mockFetch.mockResolvedValue(reply({ detail: { code: 'SOMETHING_ELSE', message: 'x' } }, 401));
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 401 });
    expect(getAccessContext().state).toBe('rejected');
  });

  it('getTripStatus: permission 403 is an error, allowlisted 403 and 401 are unauthorized', async () => {
    setAuthClient(currentClient());
    mockFetch.mockResolvedValue(err403('CONSENT_REQUIRED'));
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'error' });
    expect(getAccessContext().state).toBe('verified');
    mockFetch.mockResolvedValue(err403('ACCOUNT_DISABLED'));
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'unauthorized' });
  });

  it('/v1/session verify: 403 CONSENT_REQUIRED is an error (access kept); 403 SESSION_REVOKED rejects', async () => {
    const store = memKv();
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: BASE })));
    const fetchIdentity = jest.fn<Promise<unknown>, [AbortSignal]>();
    const c = currentClient();
    const s = createSession({ apiBaseUrl: BASE, store, authClient: () => c, fetchIdentity, now: () => new Date(), timeoutMs: 1_000 });
    expect(await s.boot()).toBe('offline_trusted');
    fetchIdentity.mockRejectedValue(new ApiError(403, 'CONSENT_REQUIRED', 'x'));
    expect(await s.verify()).toBe('error');
    expect(s.getAccessContext().state).toBe('offline_trusted');
    expect(JSON.parse(store.map.get(BINDING_KEY)!).status).toBe('active');
    fetchIdentity.mockRejectedValue(new ApiError(403, 'SESSION_REVOKED', 'x'));
    expect(await s.verify()).toBe('rejected');
    expect(s.getAccessContext().state).toBe('rejected');
  });

  it('reconciliation: a permission 403 on a status check keeps the copy, does not lock, and asks', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    mockFetch.mockResolvedValue(err403('CONSENT_REQUIRED'));
    await offline.reconcileOfflineCopies([]);
    expect(getAccessContext().state).toBe('verified');
    expect((await listCopies(mem)).map((c) => [c.tripId, c.kind])).toEqual([[TRIP, 'readable']]);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
  });

  it('legacy recovery: a permission 403 does not reject the session and binds nothing', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    for (const r of mem.rows.values()) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    const res = await recoverLegacyPackage(mem, TRIP, () => Promise.reject(new ApiError(403, 'CONSENT_REQUIRED', 'x')));
    expect(res).toEqual({ status: 'not_recovered', reason: 'server_error' });
    expect(getAccessContext().state).toBe('verified');
  });
});

describe('M-rejected-autounlock: a rejected session leaves "rejected" only through an explicit sign-in', () => {
  function world() {
    const store = memKv();
    const mode = { v: 'online' as 'online' | 'reject' | 'offline' };
    const c: AuthClient = {
      kind: 'dev',
      headers: async () => ({ 'X-Dev-User': A }),
      peekNextHeaders: () => ({ 'X-Dev-User': A }),
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: async () => undefined,
    };
    const deps: SessionDeps = {
      apiBaseUrl: BASE,
      store,
      authClient: () => c,
      fetchIdentity: async () => {
        if (mode.v === 'offline') throw new OfflineError('Network request failed');
        if (mode.v === 'reject') throw new ApiError(401, 'UNAUTHENTICATED', 'x');
        return { owner_id: A, server_instance_id: INSTANCE, auth_mode: 'dev' };
      },
      now: () => new Date(),
      timeoutMs: 1_000,
    };
    return { store, mode, deps };
  }

  it('reject -> cold start -> background verify answers 200 -> still locked; explicit sign-in -> verified', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = world();
    const s = createSession(w.deps);
    expect(await s.verify()).toBe('verified');
    w.mode.v = 'reject';
    expect(await s.verify()).toBe('rejected');
    w.mode.v = 'online';
    const cold = createSession(w.deps);
    expect(await cold.boot()).toBe('rejected');
    const g = cold.getAccessContext().generation;
    expect(await cold.verify()).toBe('rejected'); // boot/AppState background check
    expect(cold.getAccessContext()).toMatchObject({ state: 'rejected', generation: g });
    expect(JSON.parse(w.store.map.get(BINDING_KEY)!).status).toBe('rejected');
    expect(decideAccess(mem.rows.values().next().value!, cold.getAccessContext()).allowed).toBe(false);
    expect(await cold.signIn()).toBe('verified');
    expect(cold.getAccessContext().state).toBe('verified');
    expect(decideAccess(mem.rows.values().next().value!, cold.getAccessContext()).allowed).toBe(true);
  });

  it('within one run: rejected, then a background verify answering 200 keeps it locked', async () => {
    const w = world();
    const s = createSession(w.deps);
    expect(await s.verify()).toBe('verified');
    w.mode.v = 'reject';
    expect(await s.verify()).toBe('rejected');
    w.mode.v = 'online';
    expect(await s.verify()).toBe('rejected');
    expect(s.getAccessContext().state).toBe('rejected');
  });

  it('the app-wide session: AppState-style verify after an api 401 does not unlock', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await liveDevWorld();
    w.dev.simulateRejection(true);
    expect(await session.verify()).toBe('rejected');
    w.dev.simulateRejection(false);
    expect(await session.verify()).toBe('rejected');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect(await session.signIn()).toBe('verified');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });
});

describe('M-delete-all: account erasure removes only this account’s offline copies', () => {
  const THIRD = '5c4d3e2f-1a0b-4c9d-8e7f-6a5b4c3d2e1f';
  const keyStored = async (tripId: string) => (await SecureStore.getItemAsync(`offline-key-v2.${tripId}`)) !== null;
  const settle = async () => {
    for (let i = 0; i < 8; i++) await act(async () => {});
  };

  it('"Delete all my data": this account’s copy and key go; another owner’s and a legacy copy stay locked with keys and decisions', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // this account
    await downloadAs(mem, fakeIo('a', OTHER, { server: { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
    await downloadPackage(mem, fakeIo('a', THIRD), THIRD);
    for (const r of mem.rows.values()) if (r.trip_id === THIRD) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    await mem.putDecision({ trip_id: OTHER, server_key: 'k', server_instance_id: INSTANCE, decided_at: '2026-10-22T08:00:00.000Z' });
    mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
      const path = pathOf(url);
      const method = init?.method ?? 'GET';
      if (method === 'GET' && path === '/v1/trips') return reply([]);
      if (method === 'DELETE' && path === '/v1/me') return reply(null, 204);
      // A definite answer (could not find out: kept) instead of a hang that leaves getTripStatus' 10 s timeout
      // pending after the test (review round 2, L-f: "worker failed to exit gracefully").
      if (path.endsWith('/status')) return reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503);
      return new Promise(() => {});
    });
    const messages: string[] = [];
    jest.spyOn(Alert, 'alert').mockImplementation((_t, msg, buttons) => {
      messages.push(String(msg));
      void buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });
    render(<TripListScreen />);
    await settle();
    fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
    await settle();
    expect(mockFetch.mock.calls.some(([u, i]) => pathOf(u) === '/v1/me' && i?.method === 'DELETE')).toBe(true);
    const tripsLeft = [...new Set((await mem.listAll()).map((r) => r.trip_id))].sort();
    expect(tripsLeft).toEqual([OTHER, THIRD].sort());
    expect(await keyStored(TRIP)).toBe(false);
    expect(await keyStored(OTHER)).toBe(true);
    expect(await keyStored(THIRD)).toBe(true);
    expect((await mem.getDecisions()).map((d) => d.trip_id)).toEqual([OTHER]);
    expect(messages.join('\n')).toMatch(/this account’s offline copies/);
    expect(messages.join('\n')).not.toMatch(/all copies on this device/);
  });

  it('"Remove all offline copies from this device" keeps its explicit device-wide wording and still removes every copy', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await downloadAs(mem, fakeIo('a', OTHER, { server: { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
    mockFetch.mockImplementation(async (url: string) =>
      pathOf(url) === '/v1/trips'
        ? reply([])
        : pathOf(url).endsWith('/status') // see above (L-f)
          ? reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503)
          : new Promise(() => {}),
    );
    const messages: string[] = [];
    jest.spyOn(Alert, 'alert').mockImplementation((_t, msg, buttons) => {
      messages.push(String(msg));
      void buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });
    render(<TripListScreen />);
    await settle();
    fireEvent.press(screen.getByRole('button', { name: 'Remove all offline copies from this device' }));
    await settle();
    expect(await mem.listAll()).toEqual([]);
    expect(await keyStored(OTHER)).toBe(false);
    // WP-OFFLINE-GAPS-FINAL N4: says outright that other sign-ins' locked copies go too ("Delete all my data" keeps them).
    expect(messages.join('\n')).toMatch(
      /every offline copy and saved booking on this device, including locked copies saved by other sign-ins or earlier app versions/,
    );
  });
});

describe('M-inflight-download: a manifest answer that arrives after sign-out/switch reads and writes nothing', () => {
  function gatedManifest(io: ReturnType<typeof fakeIo>) {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const gm = io.getManifest;
    io.getManifest = async (id) => {
      await gate;
      return gm(id);
    };
    return () => release();
  }

  it.each([
    ['sign-out', () => setTestAccess('signed_out')],
    ['account switch', () => setTestAccess('verified', testBinding({ owner_id: B }))],
  ])('refresh, %s while the manifest is in flight: LOCKED, zero open(), no touch, no decision cleared', async (_n, change) => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await mem.putDecision({ trip_id: TRIP, server_key: 'k', server_instance_id: INSTANCE, decided_at: '2026-10-22T08:00:00.000Z' });
    const before = JSON.stringify([...mem.rows.values()]);
    const io = fakeIo('a', TRIP);
    const release = gatedManifest(io);
    const run = downloadPackage(mem, io, TRIP);
    await new Promise((r) => setImmediate(r));
    change();
    const open = jest.spyOn(crypto, 'open');
    const touch = jest.spyOn(mem, 'touch');
    const delDecision = jest.spyOn(mem, 'deleteDecision');
    release();
    await expect(run).rejects.toMatchObject({ code: 'LOCKED' });
    expect(open).not.toHaveBeenCalled();
    expect(touch).not.toHaveBeenCalled();
    expect(delDecision).not.toHaveBeenCalled();
    expect(JSON.stringify([...mem.rows.values()])).toBe(before);
    expect((await mem.getDecisions()).map((d) => d.trip_id)).toEqual([TRIP]);
  });

  it.each([
    ['sign-out', () => setTestAccess('signed_out')],
    ['account switch', () => setTestAccess('verified', testBinding({ owner_id: B }))],
  ])('first download, %s while the manifest is in flight: LOCKED, no staging row, no key', async (_n, change) => {
    const io = fakeIo('a', TRIP);
    const release = gatedManifest(io);
    const run = downloadPackage(mem, io, TRIP);
    await new Promise((r) => setImmediate(r));
    change();
    const seal = jest.spyOn(crypto, 'seal');
    release();
    await expect(run).rejects.toMatchObject({ code: 'LOCKED' });
    expect(await mem.listAll()).toEqual([]);
    expect(seal).not.toHaveBeenCalled();
    expect(io.calls).toEqual([]); // no part was requested either
  });
});

describe('LOW sign-out ordering: a failing secure store never leaves a cold start signed in', () => {
  function failingKv(failOn: (op: 'get' | 'set' | 'del', key: string) => boolean) {
    const map = new Map<string, string>();
    const ops: string[] = [];
    const kv: KeyValueStore & { map: Map<string, string>; ops: string[] } = {
      map,
      ops,
      get: async (k) => {
        if (failOn('get', k)) throw new Error('keystore unavailable');
        return map.get(k) ?? null;
      },
      set: async (k, v) => {
        ops.push(`set ${k}`);
        if (failOn('set', k)) throw new Error('keystore unavailable');
        map.set(k, v);
      },
      del: async (k) => {
        ops.push(`del ${k}`);
        if (failOn('del', k)) throw new Error('keystore unavailable');
        map.delete(k);
      },
    };
    return kv;
  }

  it('DevAuthClient.signOut deletes the stored user BEFORE writing the signed-out marker', async () => {
    const kv = failingKv(() => false);
    const dev = new DevAuthClient(A, kv);
    await dev.signIn();
    kv.ops.length = 0;
    await dev.signOut();
    expect(kv.ops).toEqual([`del ${DEV_USER_KEY}`, `set ${DEV_SIGNED_OUT_KEY}`]);
  });

  it('DevAuthClient: deleting the stored user fails -> signOut surfaces the error; a marker left by any earlier partial sign-out wins over a stored user (fail closed)', async () => {
    const kv = failingKv((op, k) => op === 'del' && k === DEV_USER_KEY);
    const dev = new DevAuthClient(A, kv);
    await dev.signIn();
    await expect(dev.signOut()).rejects.toThrow('keystore unavailable');
    expect(await dev.headers()).toEqual({}); // in memory: signed out at once
    kv.map.set(DEV_USER_KEY, B);
    kv.map.set(DEV_SIGNED_OUT_KEY, '1');
    expect(await new DevAuthClient(A, kv).headers()).toEqual({});
  });

  it('session.signOut: binding delete AND rejected-mark fail -> a separate signed-out marker keeps a cold start locked; error surfaced; explicit sign-in clears it', async () => {
    const kv = failingKv((op, k) => k === BINDING_KEY && (op === 'del' || op === 'set'));
    let calls = 0;
    const c: AuthClient = {
      kind: 'oidc',
      headers: async () => ({ Authorization: 'Bearer synthetic' }),
      credentialSubject: async () => 'synthetic-subject-a',
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: async () => undefined,
    };
    const deps: SessionDeps = {
      apiBaseUrl: BASE,
      store: kv,
      authClient: () => c,
      fetchIdentity: async () => {
        calls += 1;
        // The server authenticates this bearer client as OIDC (WP-PROVIDERS-INTEGRATION: a mismatched mode binds nothing).
        return { owner_id: A, server_instance_id: INSTANCE, auth_mode: 'oidc' };
      },
      now: () => new Date(),
      timeoutMs: 1_000,
    };
    // Verified for this OIDC client, so the stored binding records auth_mode "oidc" (a mismatched mode restores nothing).
    kv.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: BASE, owner_id: A, auth_mode: 'oidc', credential_subject: 'synthetic-subject-a' })));
    const s = createSession(deps);
    expect(await s.boot()).toBe('offline_trusted');
    await expect(s.signOut()).rejects.toThrow('keystore unavailable');
    expect(s.getAccessContext().state).toBe('signed_out');
    expect(kv.map.get(BINDING_KEY)).toContain('"status":"active"'); // could not be changed
    const cold = createSession(deps);
    expect(await cold.boot()).toBe('signed_out');
    calls = 0;
    expect(await cold.verify()).toBe('signed_out');
    expect(calls).toBe(0);
    // The explicit sign-in path (store healthy again) replaces the binding and clears the marker.
    const healthy = failingKv(() => false);
    for (const [k, v] of kv.map) healthy.map.set(k, v);
    const s2 = createSession({ ...deps, store: healthy });
    expect(await s2.boot()).toBe('signed_out');
    expect(await s2.signIn()).toBe('verified');
    expect(await createSession({ ...deps, store: healthy }).boot()).toBe('offline_trusted');
  });
});

describe('LOW locked trip screen: size and recovery offer without decrypting anything', () => {
  const settle = async () => {
    for (let i = 0; i < 8; i++) await act(async () => {});
  };
  const THIRD = '5c4d3e2f-1a0b-4c9d-8e7f-6a5b4c3d2e1f';

  it('opening a locked copy’s route makes zero open() calls even when other readable copies exist; size is shown', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // readable
    await downloadPackage(mem, fakeIo('a', THIRD), THIRD); // readable
    await downloadAs(mem, fakeIo('a', OTHER, { server: { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
    const size = await mem.sizeBytes(OTHER);
    const open = jest.spyOn(crypto, 'open');
    render(<OfflineTripScreen tripId={OTHER} />);
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(screen.getByText(sizeText(size))).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Check if this copy is mine/ })).toBeNull();
  });

  it('a legacy (unknown-origin) copy still gets the explicit recovery offer, with nothing decrypted', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // readable
    await downloadPackage(mem, fakeIo('a', OTHER), OTHER);
    for (const r of mem.rows.values()) if (r.trip_id === OTHER) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    const open = jest.spyOn(crypto, 'open');
    render(<OfflineTripScreen tripId={OTHER} />);
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: /Check if this copy is mine/ })).toBeTruthy();
  });
});

describe('LOW copyFor reads only the requested trip', () => {
  it('copyFor(trip) decrypts only that trip’s manifest, never other readable copies', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await downloadPackage(mem, fakeIo('a', OTHER), OTHER);
    const open = jest.spyOn(crypto, 'open');
    const c = await copyFor(mem, OTHER);
    expect(c).toMatchObject({ kind: 'readable', tripId: OTHER });
    expect(open.mock.calls.map((call) => call[0])).toEqual([OTHER]);
  });
});

describe('LOW repository trust: callers cannot widen access', () => {
  it('downloadPackage refuses an Io whose server() is not the session’s verified binding identity; nothing written', async () => {
    for (const server of [
      { apiBaseUrl: BASE, ownerId: B, serverInstanceId: INSTANCE },
      { apiBaseUrl: 'https://other.synthetic.invalid', ownerId: A, serverInstanceId: INSTANCE },
      { apiBaseUrl: BASE, ownerId: A, serverInstanceId: 'inst-other' },
    ]) {
      await expect(downloadPackage(mem, fakeIo('a', TRIP, { server, instance: server.serverInstanceId }), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
      expect(await mem.listAll()).toEqual([]);
    }
  });

  it('loadOfflineTrip / listCopies / copyFor with a caller-supplied verified context while the live session is signed out: locked, nothing decrypted', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const permissive = getAccessContext();
    setTestAccess('signed_out');
    const open = jest.spyOn(crypto, 'open');
    expect((await loadOfflineTrip(mem, TRIP, permissive)).status).toBe('locked');
    expect((await listCopies(mem, permissive)).map((c) => c.kind)).toEqual(['locked']);
    expect((await copyFor(mem, TRIP, permissive))?.kind).toBe('locked');
    expect(open).not.toHaveBeenCalled();
  });

  it('a caller-supplied context may still be MORE restrictive than the live session', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const restrictive = { ...getAccessContext(), state: 'signed_out' as const, binding: null };
    expect((await loadOfflineTrip(mem, TRIP, restrictive)).status).toBe('locked');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });
});
