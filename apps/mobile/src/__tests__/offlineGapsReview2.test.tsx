/**
 * Reproducers for the second and third independent review rounds of WP-OFFLINE-GAPS (H-R1, LOW L-a … L-e; round 3:
 * M-R3-1, L-R3-1, L-R3-4). Each test was run red on the code before its fix unless marked as a positive control.
 * Synthetic identities, tokens and data only. Jest simulation (in-memory store, mocked secure store): NOT device
 * evidence.
 */
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { ApiError, OfflineError, getAuthClient, setAuthClient } from '../api/client';
import { DEV_SIGNED_OUT_KEY, DEV_USER_KEY, DevAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import {
  BINDING_KEY,
  SIGNED_OUT_MARKER_KEY,
  accessAllowedState,
  createSession,
  getAccessContext,
  parseBinding,
  session,
  type AccessContext,
  type Session,
  type SessionDeps,
} from '../auth/session';
import * as offline from '../offline';
import * as crypto from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import * as pkg from '../offline/package';
import { OfflinePackageError, downloadPackage, loadOfflineTrip } from '../offline/package';
import { resetPrompts } from '../offline/prompts';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { setTestAccess, testBinding } from '../test-utils/session';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const BASE = testBinding().api_base_url;
const A = testBinding().owner_id; // 'dev-traveler'
const B = 'owner-b';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) });
const flush = async (n = 4) => {
  for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r));
};

function memKv(): KeyValueStore & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return { map, get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

/** Holds the secure-store delete of the binding until released (the sign-in switch window stays open). */
function gateBindingDelete(): () => void {
  let release!: () => void;
  const gate = new Promise<void>((r) => (release = r));
  const realDel = SecureStore.deleteItemAsync;
  jest.spyOn(SecureStore, 'deleteItemAsync').mockImplementation(async (k: string, o?: SecureStore.SecureStoreOptions) => {
    if (k === BINDING_KEY) await gate;
    return realDel(k, o);
  });
  return release;
}

/**
 * The app-wide session with a real DevAuthClient and a fake development server that echoes the X-Dev-User it was
 * SENT on GET /v1/session. `net.hold` delays answers (the request is already sent). Starts verified as A.
 */
async function liveDev() {
  const dev = new DevAuthClient(A, memKv());
  setAuthClient(dev);
  const net = { online: true, hold: null as Promise<void> | null, calls: 0 };
  mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
    if (new URL(url).pathname !== '/v1/session') return new Promise(() => {});
    net.calls += 1;
    const user = init.headers['X-Dev-User'];
    const reachable = net.online; // decided when the request is sent
    if (net.hold) await net.hold;
    if (!reachable) throw new TypeError('Network request failed');
    if (!user) return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
    return reply({ owner_id: user, server_instance_id: INSTANCE, auth_mode: 'dev' });
  });
  session.forceForTests('none', null);
  expect(await session.verify()).toBe('verified');
  expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: A } });
  return { dev, net };
}

/** The invariant of H-R1: readable only for the owner the CURRENT credential was verified as. */
function readableOwner(ctx: AccessContext): string | null {
  return accessAllowedState(ctx.state) ? (ctx.binding?.owner_id ?? null) : null;
}

async function expectAFailsClosedForB(dev: DevAuthClient) {
  expect(await dev.headers()).toEqual({ 'X-Dev-User': B });
  expect(readableOwner(getAccessContext())).not.toBe(A);
  expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
  const stored = parseBinding(await SecureStore.getItemAsync(BINDING_KEY));
  expect(stored?.status === 'active' ? stored.owner_id : null).not.toBe(A); // a cold start cannot trust A either
}

/**
 * An OIDC-shaped AuthClient: no peekHeaders/peekNextHeaders (the identity provider decides the subject), and
 * signIn() is a browser flow that stays open until the test finishes (`finish(i, token)`) or cancels it
 * (`finish(i, null)`). Each synthetic token maps to one owner on the fake server. Unless `subject: false`, it
 * implements credentialSubject() (the subject it signed in with, persisted with the token) as the contract asks.
 */
function oidcWorld(opts: { peek?: boolean; subject?: boolean } = {}) {
  const store = memKv();
  const tok = { current: 'tok-a' as string | null };
  const owners: Record<string, string> = { 'tok-a': A, 'tok-b': B };
  const browsers: { finish: (t: string | null) => void }[] = [];
  const header = (): Record<string, string> => (tok.current ? { Authorization: `Bearer ${tok.current}` } : {});
  const client: AuthClient = {
    kind: 'oidc',
    headers: async () => header(),
    ...(opts.peek ? { peekHeaders: () => header() } : {}),
    ...(opts.subject === false ? {} : { credentialSubject: async () => (tok.current ? `synthetic-sub-${tok.current}` : null) }),
    signIn: () =>
      new Promise<void>((resolve, reject) => {
        browsers.push({
          finish: (t) => {
            if (t === null) reject(new Error('sign-in cancelled'));
            else {
              tok.current = t;
              resolve();
            }
          },
        });
      }),
    signOut: async () => {
      tok.current = null;
    },
    onUnauthorized: async () => undefined,
  };
  const net = { online: true, calls: 0 };
  const deps: SessionDeps = {
    apiBaseUrl: BASE,
    store,
    authClient: () => client,
    fetchIdentity: async () => {
      net.calls += 1;
      const sent = header().Authorization?.slice('Bearer '.length);
      await Promise.resolve();
      if (!net.online) throw new OfflineError('Network request failed');
      if (!sent) throw new ApiError(401, 'UNAUTHENTICATED', 'x');
      return { owner_id: owners[sent], server_instance_id: INSTANCE, auth_mode: 'oidc' };
    },
    now: () => new Date(),
    timeoutMs: 1_000,
  };
  const s = createSession(deps);
  const ownerNow = () => (tok.current ? owners[tok.current] : null);
  /** Readable (and a persisted active binding) only ever for the owner of the token that is current now. */
  const expectInvariant = (sess: Session = s) => {
    const r = readableOwner(sess.getAccessContext());
    if (r !== null) expect(r).toBe(ownerNow());
    const stored = parseBinding(store.map.get(BINDING_KEY) ?? null);
    if (stored?.status === 'active') expect(stored.owner_id).toBe(ownerNow());
  };
  return { s, store, tok, net, deps, client, browsers, finish: (i: number, t: string | null) => browsers[i].finish(t), expectInvariant };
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

describe('H-R1: a background verify during the sign-in switch window never re-unlocks the previous owner', () => {
  it('switch window: background verify must not unlock A for credential B (reviewer reproducer)', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const { dev, net } = await liveDev();
    const release = gateBindingDelete();
    dev.selectUser(B);
    const p = session.signIn();
    const bg = session.verify(); // AppState 'active' while the sign-in is pending
    await flush(2);
    net.online = false;
    release();
    await p;
    await bg;
    await expectAFailsClosedForB(dev);
  });

  it('positive control: background verify started in the window, answered as A after client.signIn() switched to B: stale', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const { dev, net } = await liveDev();
    let answer!: () => void;
    net.hold = new Promise<void>((r) => (answer = r));
    dev.selectUser(B);
    const p = session.signIn();
    const bg = session.verify();
    for (let i = 0; i < 20 && dev.peekHeaders()?.['X-Dev-User'] !== B; i++) await flush(1);
    expect(dev.peekHeaders()).toEqual({ 'X-Dev-User': B }); // the AuthClient switched; the A answer is still out
    answer();
    net.hold = null;
    net.online = false;
    expect(await bg).toBe('stale');
    // The sign-in's own check of B was sent while online: B verified (or unreachable); never A.
    expect(['verified', 'unreachable']).toContain(await p);
    await expectAFailsClosedForB(dev);
  });

  it('positive control: a background verify sent as A BEFORE sign-in started, answered before client.signIn(), is stale', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const { dev, net } = await liveDev();
    let answer!: () => void;
    net.hold = new Promise<void>((r) => (answer = r));
    const bg = session.verify();
    await flush(2);
    const release = gateBindingDelete();
    dev.selectUser(B);
    const p = session.signIn();
    answer();
    net.hold = null;
    expect(await bg).toBe('stale');
    net.online = false;
    release();
    expect(await p).toBe('unreachable');
    await expectAFailsClosedForB(dev);
  });

  it('positive control: a background verify sent as A before sign-in, answered after client.signIn(): stale', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const { dev, net } = await liveDev();
    let answer!: () => void;
    net.hold = new Promise<void>((r) => (answer = r));
    const bg = session.verify();
    await flush(2);
    dev.selectUser(B);
    const p = session.signIn();
    for (let i = 0; i < 20 && dev.peekHeaders()?.['X-Dev-User'] !== B; i++) await flush(1);
    answer();
    net.hold = null;
    net.online = false;
    expect(await bg).toBe('stale');
    expect(await p).toBe('unreachable');
    await expectAFailsClosedForB(dev);
  });

  it('OIDC-shaped client: the AppState verify fired during the browser sign-in is stale, sends nothing, writes nothing', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    const p = w.s.signIn();
    await flush();
    expect(w.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    const calls = w.net.calls;
    expect(await w.s.verify()).toBe('stale'); // the browser sign-in backgrounded the app; it returns to 'active'
    expect(w.net.calls).toBe(calls);
    expect(w.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    expect(w.store.map.has(BINDING_KEY)).toBe(false);
    w.net.online = false;
    w.finish(0, 'tok-b');
    expect(await p).toBe('unreachable');
    expect(w.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    w.expectInvariant();
    w.net.online = true;
    expect(await w.s.verify()).toBe('verified');
    expect(w.s.getAccessContext().binding?.owner_id).toBe(B);
    w.expectInvariant();
  });

  it.each([
    ['the first switch finishes first', [0, 1]],
    ['the second switch finishes first', [1, 0]],
  ] as const)('concurrent double sign-in (%s): never readable for another owner than the current credential', async (_n, order) => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    const p1 = w.s.signIn();
    const p2 = w.s.signIn();
    await flush();
    w.finish(order[0], 'tok-b'); // switches to B; its own check of B is answered while the other sign-in is pending
    await flush(8);
    w.expectInvariant();
    w.net.online = false;
    w.finish(order[1], 'tok-a'); // switches back to A; the server cannot be reached
    await Promise.allSettled([p1, p2]);
    w.expectInvariant();
    expect(readableOwner(w.s.getAccessContext())).toBeNull();
  });

  it('(b) an AuthClient whose peekNextHeaders promised the same credential but switched: locked after client.signIn()', async () => {
    const w = oidcWorld({ peek: true });
    const liar: AuthClient = { ...w.client, peekNextHeaders: () => ({ Authorization: 'Bearer tok-a' }) };
    const s = createSession({ ...w.deps, authClient: () => liar });
    expect(await s.verify()).toBe('verified');
    w.net.online = false;
    const p = s.signIn();
    await flush();
    expect(s.getAccessContext().state).toBe('verified'); // promised: same credential, no lock yet
    w.finish(0, 'tok-b');
    expect(await p).toBe('unreachable');
    expect(readableOwner(s.getAccessContext())).toBeNull();
    expect(w.store.map.has(BINDING_KEY)).toBe(false);
  });

  it('(c) the AuthClient switched directly (not through session.signIn): the session itself is no longer readable', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const { dev } = await liveDev();
    const g = getAccessContext().generation;
    const notified = jest.fn();
    const unsubscribe = session.subscribe(notified);
    dev.selectUser(B);
    await dev.signIn(); // a contract violation: the credential changed without the session knowing
    const open = jest.spyOn(crypto, 'open');
    const ctx = getAccessContext();
    expect(readableOwner(ctx)).toBeNull();
    expect(ctx.generation).toBeGreaterThan(g);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect(open).not.toHaveBeenCalled();
    await flush();
    expect(notified).toHaveBeenCalled();
    expect(await SecureStore.getItemAsync(BINDING_KEY)).toBeNull();
    unsubscribe();
  });

  it('(c) same with an OIDC-shaped client that can peek: switched token -> not readable at once', async () => {
    const w = oidcWorld({ peek: true });
    expect(await w.s.verify()).toBe('verified');
    w.tok.current = 'tok-b'; // e.g. a token for another subject written directly into the token store
    expect(readableOwner(w.s.getAccessContext())).toBeNull();
    await flush();
    expect(w.store.map.has(BINDING_KEY)).toBe(false);
  });

  it('E/F stay green: a same-owner re-sign-in while offline keeps A readable with no remount', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const { net } = await liveDev();
    session.markExpired();
    const g = getAccessContext().generation;
    net.online = false;
    expect(await session.signIn()).toBe('unreachable');
    expect(getAccessContext()).toMatchObject({ state: 'offline_trusted', binding: { owner_id: A }, generation: g });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
    net.online = true;
    expect(await session.signIn()).toBe('verified');
    expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: A } });
  });
});

describe('L-a: a cancelled or failed OIDC-shaped sign-in is fail-closed but recoverable', () => {
  it('cancelled browser sign-in with the credential unchanged: A is readable again (offline), the binding restored', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    w.net.online = false;
    const p = w.s.signIn();
    await flush();
    // Fail closed while the browser is open: locked, and a cold start in this window trusts nothing.
    expect(w.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    expect(w.store.map.has(BINDING_KEY)).toBe(false);
    w.finish(0, null);
    await expect(p).rejects.toThrow('sign-in cancelled');
    expect(w.s.getAccessContext()).toMatchObject({ state: 'offline_trusted', binding: { owner_id: A } });
    expect(parseBinding(w.store.map.get(BINDING_KEY) ?? null)).toMatchObject({ owner_id: A, status: 'active' });
    w.expectInvariant();
    expect(await createSession(w.deps).boot()).toBe('offline_trusted'); // also after a restart
    w.net.online = true;
    expect(await w.s.verify()).toBe('verified');
  });

  it('failed sign-in that DID change the credential (token cleared): stays locked, nothing restored', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    const p = w.s.signIn();
    await flush();
    w.tok.current = null; // the provider flow cleared the old token before failing
    w.finish(0, null);
    await expect(p).rejects.toThrow('sign-in cancelled');
    expect(readableOwner(w.s.getAccessContext())).toBeNull();
    expect(w.store.map.has(BINDING_KEY)).toBe(false);
  });

  it('a background verify during the cancelled sign-in changes nothing, and the restore still holds the invariant', async () => {
    const w = oidcWorld({ peek: true });
    expect(await w.s.verify()).toBe('verified');
    const p = w.s.signIn();
    await flush();
    expect(await w.s.verify()).toBe('stale');
    w.finish(0, null);
    await expect(p).rejects.toThrow('sign-in cancelled');
    expect(w.s.getAccessContext()).toMatchObject({ state: 'offline_trusted', binding: { owner_id: A } });
    w.tok.current = 'tok-b'; // any later direct switch still fails closed (H-R1 c)
    expect(readableOwner(w.s.getAccessContext())).toBeNull();
  });
});

describe('L-b: a failed sign-out never unlocks after a restart', () => {
  function signOutWorld(fail: { devUserDel?: boolean; markerSet?: boolean; markerGetOnce?: boolean } = {}) {
    const devKv = memKv();
    devKv.map.set(DEV_USER_KEY, A); // signed in earlier as A
    const devDel = devKv.del;
    devKv.del = async (k) => {
      if (fail.devUserDel && k === DEV_USER_KEY) throw new Error('keystore unavailable');
      return devDel(k);
    };
    const store = memKv();
    const set = store.set;
    const get = store.get;
    store.set = async (k, v) => {
      if (fail.markerSet && k === SIGNED_OUT_MARKER_KEY) throw new Error('keystore unavailable');
      return set(k, v);
    };
    store.get = async (k) => {
      if (fail.markerGetOnce && k === SIGNED_OUT_MARKER_KEY) {
        fail.markerGetOnce = false;
        throw new Error('keystore unavailable');
      }
      return get(k);
    };
    const net = { online: true, calls: 0 };
    const make = () => {
      const dev = new DevAuthClient(A, devKv);
      const s = createSession({
        apiBaseUrl: BASE,
        store,
        authClient: () => dev,
        fetchIdentity: async () => {
          net.calls += 1;
          const u = (await dev.headers())['X-Dev-User'];
          if (!net.online) throw new OfflineError('Network request failed');
          if (!u) throw new ApiError(401, 'UNAUTHENTICATED', 'x');
          return { owner_id: u, server_instance_id: INSTANCE, auth_mode: 'dev' };
        },
        now: () => new Date(),
        timeoutMs: 1_000,
      });
      return { dev, s };
    };
    return { devKv, store, net, make };
  }

  it('the development user cannot be deleted: sign-out fails, and a restart comes up signed out; a background verify unlocks nothing', async () => {
    const w = signOutWorld({ devUserDel: true });
    const { s } = w.make();
    expect(await s.verify()).toBe('verified');
    await expect(s.signOut()).rejects.toThrow('keystore unavailable');
    expect(w.devKv.map.get(DEV_USER_KEY)).toBe(A); // the credential survived on disk
    const cold = w.make();
    expect(await cold.s.boot()).toBe('signed_out');
    const calls = w.net.calls;
    expect(await cold.s.verify()).toBe('signed_out');
    expect(w.net.calls).toBe(calls);
    expect(readableOwner(cold.s.getAccessContext())).toBeNull();
  });

  it('the development user cannot be deleted AND the marker cannot be written: the binding is kept as rejected, so a restart stays locked', async () => {
    const w = signOutWorld({ devUserDel: true, markerSet: true });
    const { s } = w.make();
    expect(await s.verify()).toBe('verified');
    await expect(s.signOut()).rejects.toThrow('keystore unavailable');
    const cold = w.make();
    expect(await cold.s.boot()).toBe('rejected');
    expect(await cold.s.verify()).toBe('rejected'); // the server answers 200 for A: still not unlocked
    expect(readableOwner(cold.s.getAccessContext())).toBeNull();
  });

  it('a background verify never leaves "none" while the signed-out marker is stored (boot could not read it)', async () => {
    const w = signOutWorld();
    const { s } = w.make();
    expect(await s.verify()).toBe('verified');
    await s.signOut();
    // The same storage on a device whose first marker read fails, with the development user still stored.
    const failing = signOutWorld({ markerGetOnce: true });
    for (const [k, v] of w.store.map) failing.store.map.set(k, v);
    for (const [k, v] of w.devKv.map) failing.devKv.map.set(k, v);
    failing.devKv.map.delete(DEV_SIGNED_OUT_KEY);
    failing.devKv.map.set(DEV_USER_KEY, A);
    const cold = failing.make();
    expect(await cold.s.boot()).toBe('none'); // the marker read failed
    const calls = failing.net.calls;
    expect(await cold.s.verify()).toBe('signed_out');
    expect(failing.net.calls).toBe(calls);
    expect(readableOwner(cold.s.getAccessContext())).toBeNull();
  });

  it('after a successful sign-out the marker stays until the explicitly signed-in credential is verified (also by a later check of this run)', async () => {
    const w = signOutWorld();
    const { s } = w.make();
    expect(await s.verify()).toBe('verified');
    await s.signOut();
    expect(w.store.map.has(SIGNED_OUT_MARKER_KEY)).toBe(true);
    expect(await w.make().s.boot()).toBe('signed_out');
    w.net.online = false;
    expect(await s.signIn()).toBe('unreachable');
    expect(w.store.map.has(SIGNED_OUT_MARKER_KEY)).toBe(true);
    expect(await w.make().s.boot()).toBe('signed_out'); // not verified yet: a restart now stays signed out
    w.net.online = true;
    expect(await s.verify()).toBe('verified'); // this run: the user explicitly signed in, now verified
    expect(w.store.map.has(SIGNED_OUT_MARKER_KEY)).toBe(false);
    expect(await w.make().s.boot()).toBe('offline_trusted');
  });
});

describe('L-c: a rejection that cannot be written to the binding still locks a cold start', () => {
  it('status "rejected" AND the fallback delete fail: a signed-out marker keeps the next start locked', async () => {
    const store = memKv();
    const failing = { on: false };
    const set = store.set;
    const del = store.del;
    store.set = async (k, v) => {
      if (failing.on && k === BINDING_KEY) throw new Error('keystore unavailable');
      return set(k, v);
    };
    store.del = async (k) => {
      if (failing.on && k === BINDING_KEY) throw new Error('keystore unavailable');
      return del(k);
    };
    const mode = { reject: false };
    const client: AuthClient = {
      kind: 'oidc',
      headers: async () => ({ Authorization: 'Bearer tok-a' }),
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: async () => undefined,
    };
    const deps: SessionDeps = {
      apiBaseUrl: BASE,
      store,
      authClient: () => client,
      fetchIdentity: async () => {
        if (mode.reject) throw new ApiError(401, 'UNAUTHENTICATED', 'x');
        return { owner_id: A, server_instance_id: INSTANCE, auth_mode: 'oidc' };
      },
      now: () => new Date(),
      timeoutMs: 1_000,
    };
    const s = createSession(deps);
    expect(await s.verify()).toBe('verified');
    failing.on = true;
    mode.reject = true;
    expect(await s.verify()).toBe('rejected');
    expect(parseBinding(store.map.get(BINDING_KEY) ?? null)?.status).toBe('active'); // could not be changed
    mode.reject = false;
    const cold = createSession(deps);
    const booted = await cold.boot();
    expect(accessAllowedState(booted)).toBe(false);
    expect(await cold.verify()).not.toBe('verified'); // the server answers 200 again: still locked
    expect(readableOwner(cold.getAccessContext())).toBeNull();
  });
});

describe('L-d: "Delete all my data" reports what it could not remove and never races a download', () => {
  const settle = async () => {
    for (let i = 0; i < 8; i++) await act(async () => {});
  };
  const pathOf = (url: unknown) => new URL(String(url)).pathname;
  const meDeleted = () => mockFetch.mock.calls.some(([u, i]) => pathOf(u) === '/v1/me' && i?.method === 'DELETE');
  function server() {
    mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
      const method = init?.method ?? 'GET';
      if (method === 'GET' && pathOf(url) === '/v1/trips') return reply([]);
      if (method === 'DELETE' && pathOf(url) === '/v1/me') return reply(null, 204);
      // Status checks get a definite answer (kept): a hang would leave getTripStatus' 10 s timer running (L-f).
      if (pathOf(url).endsWith('/status')) return reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503);
      return new Promise(() => {});
    });
  }
  function confirmEverything(messages: string[] = []) {
    jest.spyOn(Alert, 'alert').mockImplementation((_t, msg, buttons) => {
      messages.push(String(msg));
      void buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });
    return messages;
  }

  it('copies kept (sign-in changed) or BUSY are reported with a generic message, not dropped', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await downloadPackage(mem, fakeIo('a', OTHER), OTHER);
    server();
    confirmEverything();
    jest.spyOn(pkg, 'removeTripIfReadable').mockImplementation(async (_s, tripId) => {
      if (tripId === TRIP) return 'kept';
      throw new OfflinePackageError('BUSY', 'An offline-copy operation for this trip is already running.');
    });
    render(<TripListScreen />);
    await settle();
    fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
    await settle();
    expect(meDeleted()).toBe(true);
    const notice = screen.getByText(/Some offline copies of this account could not be removed from this device/);
    expect(String(notice.props.children)).toMatch(/Remove all offline copies from this device/);
    expect(String(notice.props.children)).not.toMatch(new RegExp(`vegas-pilot-2026|${TRIP}|${OTHER}`)); // generic
  });

  it('refuses to start while an offline download is running: nothing is deleted on the server or the device', async () => {
    server();
    confirmEverything();
    const io = fakeIo('a', TRIP);
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    io.onPart = () => gate;
    const dl = downloadPackage(mem, io, TRIP);
    try {
      render(<TripListScreen />);
      await settle();
      fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
      await settle();
      expect(meDeleted()).toBe(false);
      expect(screen.getByText(/An offline download is still running/)).toBeTruthy();
    } finally {
      release();
      await dl.catch(() => undefined);
    }
    expect((await mem.listAll()).length).toBeGreaterThan(0);
  });

  it('the confirmation says copies of earlier app versions or other sign-ins stay locked and how to remove them', async () => {
    server();
    const messages: string[] = [];
    jest.spyOn(Alert, 'alert').mockImplementation((_t, msg) => void messages.push(String(msg)));
    render(<TripListScreen />);
    await settle();
    fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
    const text = messages.join(' ');
    expect(text).toMatch(/this account’s offline copies/);
    expect(text).toMatch(/earlier app versions or other sign-ins stay locked on this device/);
    expect(text).toMatch(/Remove all offline copies/);
  });
});

/** App-wide session verified as A through a real /v1/session answer, with a client that cannot peek its headers. */
async function oidcVerified() {
  const tok = { current: 'tok-a' };
  const client: AuthClient = {
    kind: 'oidc',
    headers: async () => ({ Authorization: `Bearer ${tok.current}` }),
    signIn: async () => undefined,
    signOut: async () => undefined,
    onUnauthorized: async () => undefined,
  };
  setAuthClient(client);
  mockFetch.mockImplementation(async (url: string) =>
    new URL(url).pathname === '/v1/session' ? reply({ owner_id: A, server_instance_id: INSTANCE, auth_mode: 'oidc' }) : new Promise(() => {}),
  );
  session.forceForTests('none', null);
  expect(await session.verify()).toBe('verified');
  return { tok, switchTo: (t: string) => void (tok.current = t) };
}

describe('L-e: a download re-checks the credential before decrypting staged parts or deleting anything', () => {
  it('credential switched while the last part is fetched: no open() after the switch, nothing activated', async () => {
    const w = await oidcVerified();
    const io = fakeIo('a', TRIP);
    const open = jest.spyOn(crypto, 'open');
    let opensAtSwitch = -1;
    io.onPart = async () => {
      if (io.calls.length === 3) {
        w.switchTo('tok-b');
        opensAtSwitch = open.mock.calls.length;
      }
    };
    await expect(downloadPackage(mem, io, TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(opensAtSwitch).toBeGreaterThanOrEqual(0);
    expect(open.mock.calls.length).toBe(opensAtSwitch);
    expect((await mem.listAll()).some((r) => r.state === 'active')).toBe(false);
  });

  it('credential switched, then PACKAGE_CHANGED: the staged download is not deleted (LOCKED, no retry)', async () => {
    const w = await oidcVerified();
    const io = fakeIo('a', TRIP);
    const del = jest.spyOn(mem, 'deletePackage');
    io.fail = (_name, n) => {
      if (n !== 2) return null;
      w.switchTo('tok-b');
      return new ApiError(409, 'PACKAGE_CHANGED', 'changed');
    };
    await expect(downloadPackage(mem, io, TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(del).not.toHaveBeenCalled();
    expect((await mem.listAll()).map((r) => r.state)).toEqual(['staging']);
  });

  it('credential switched during touch() of an up-to-date copy: the keep decision is not deleted', async () => {
    const w = await oidcVerified();
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    await mem.putDecision({ trip_id: TRIP, server_key: 'k', server_instance_id: INSTANCE, decided_at: '2026-10-22T08:00:00.000Z' });
    const touch = mem.touch.bind(mem);
    jest.spyOn(mem, 'touch').mockImplementation(async (...args: Parameters<typeof mem.touch>) => {
      w.switchTo('tok-b');
      return touch(...args);
    });
    const delDecision = jest.spyOn(mem, 'deleteDecision');
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(delDecision).not.toHaveBeenCalled();
    expect((await mem.getDecisions()).map((d) => d.trip_id)).toEqual([TRIP]);
  });
});

describe('M-R3-1: boot() never restores a binding across a sign-in, nor one the restored credential cannot be tied to', () => {
  /** A new process on the same storage whose first headers() call (the one boot() makes) waits for `release`. */
  function gatedRestart(w: ReturnType<typeof oidcWorld>) {
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    let first = true;
    const gated: AuthClient = {
      ...w.client,
      headers: async () => {
        if (first) {
          first = false;
          await gate;
        }
        return w.client.headers();
      },
    };
    return { s: createSession({ ...w.deps, authClient: () => gated }), release };
  }

  it('boot awaiting headers() while a sign-in switches to B (offline): A is not readable with B, now or after a restart (reviewer scenario)', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified'); // A's binding persisted
    const r = gatedRestart(w);
    const booting = r.s.boot();
    await flush();
    const p = r.s.signIn();
    await flush();
    w.net.online = false;
    w.finish(0, 'tok-b');
    expect(await p).toBe('unreachable');
    r.release();
    await booting;
    expect(readableOwner(r.s.getAccessContext())).toBeNull();
    // The sign-in started from a locked state, so A's stored binding was not touched: it stays restorable ONLY with
    // A's own credential (subject tie). With B's credential a cold start restores nothing.
    expect(parseBinding(w.store.map.get(BINDING_KEY) ?? null)).toMatchObject({ owner_id: A, credential_subject: 'synthetic-sub-tok-a' });
    const cold = createSession(w.deps);
    await cold.boot();
    expect(readableOwner(cold.getAccessContext())).toBeNull(); // A's binding cannot be tied to B's credential
    w.net.online = true;
    expect(await r.s.verify()).toBe('verified');
    w.expectInvariant(r.s); // B verified online: the stored binding now speaks for B
  });

  it('boot finishing while a sign-in is still pending restores nothing (stays locked)', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    const r = gatedRestart(w);
    const booting = r.s.boot();
    await flush();
    const p = r.s.signIn();
    await flush();
    r.release();
    expect(accessAllowedState(await booting)).toBe(false);
    expect(readableOwner(r.s.getAccessContext())).toBeNull();
    w.net.online = false;
    w.finish(0, 'tok-a');
    expect(await p).toBe('unreachable');
    expect(readableOwner(r.s.getAccessContext())).toBeNull(); // fail closed; an online verify unlocks it
    w.net.online = true;
    expect(await r.s.verify()).toBe('verified');
  });

  it('an OIDC-shaped client that cannot tie its credential to the binding (no credentialSubject): a cold start restores nothing', async () => {
    const w = oidcWorld({ subject: false });
    expect(await w.s.verify()).toBe('verified');
    expect(parseBinding(w.store.map.get(BINDING_KEY) ?? null)).toMatchObject({ owner_id: A, status: 'active' });
    expect(await createSession(w.deps).boot()).toBe('none');
  });

  it('a binding verified with subject A is not restored when the stored credential is for subject B', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    w.tok.current = 'tok-b'; // e.g. the app was killed after the browser flow stored B's token
    expect(await createSession(w.deps).boot()).toBe('none');
    w.tok.current = 'tok-a';
    expect(await createSession(w.deps).boot()).toBe('offline_trusted'); // positive control: same subject
  });

  it('positive control (F): the development client still restores its owner offline after a restart', async () => {
    const store = memKv();
    const devKv = memKv();
    devKv.map.set(DEV_USER_KEY, A);
    const make = () => {
      const dev = new DevAuthClient(A, devKv);
      return createSession({
        apiBaseUrl: BASE,
        store,
        authClient: () => dev,
        fetchIdentity: async () => ({ owner_id: (await dev.headers())['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' }),
        now: () => new Date(),
        timeoutMs: 1_000,
      });
    };
    expect(await make().verify()).toBe('verified');
    const cold = make();
    expect(await cold.boot()).toBe('offline_trusted');
    expect(readableOwner(cold.getAccessContext())).toBe(A);
  });
});

describe('L-R3-1: a rejection during the sign-in window is not lost', () => {
  it('reject() while a sign-in is pending, then the sign-in is cancelled: A is not restored; rejected, also after a restart', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    w.net.online = false;
    const p = w.s.signIn();
    await flush();
    expect(w.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    await w.s.reject(); // a request sent with tok-a was answered 401 meanwhile
    w.finish(0, null);
    await expect(p).rejects.toThrow('sign-in cancelled');
    expect(readableOwner(w.s.getAccessContext())).toBeNull();
    expect(w.s.getAccessContext().state).toBe('rejected');
    expect(parseBinding(w.store.map.get(BINDING_KEY) ?? null)?.status).toBe('rejected');
    expect(await createSession(w.deps).boot()).toBe('rejected');
    w.net.online = true;
    expect(await w.s.verify()).toBe('rejected'); // only an explicit sign-in lifts it
  });

  it('positive control: without a rejection the cancelled sign-in still restores A (L-a)', async () => {
    const w = oidcWorld();
    expect(await w.s.verify()).toBe('verified');
    w.net.online = false;
    const p = w.s.signIn();
    await flush();
    w.finish(0, null);
    await expect(p).rejects.toThrow('sign-in cancelled');
    expect(w.s.getAccessContext()).toMatchObject({ state: 'offline_trusted', binding: { owner_id: A } });
  });
});

describe('L-R3-4: a download re-checks the credential before purging or deleting staged data', () => {
  /** Leaves an unfinished download (staging) of `variant` as the verified credential. */
  async function interrupted(variant: string) {
    const io = fakeIo(variant, TRIP);
    io.fail = (_name, n) => (n === 2 ? new OfflineError('Network request failed') : null);
    await expect(downloadPackage(mem, io, TRIP)).rejects.toThrow('Network request failed');
    expect((await mem.listAll()).map((r) => r.state)).toEqual(['staging']);
  }

  it('credential switched while the active copy is checked and found unreadable: the copy is not purged', async () => {
    const w = await oidcVerified();
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    jest.spyOn(crypto, 'open').mockImplementationOnce(async () => {
      w.switchTo('tok-b');
      throw new crypto.KeyMissingError('key lost');
    });
    const deleteTrip = jest.spyOn(mem, 'deleteTrip');
    const destroyKey = jest.spyOn(crypto, 'destroyKey');
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(deleteTrip).not.toHaveBeenCalled();
    expect(destroyKey).not.toHaveBeenCalled();
    expect((await mem.listAll()).map((r) => r.state)).toEqual(['active']);
  });

  it('credential switched before an older unfinished download is dropped: it is not deleted', async () => {
    const w = await oidcVerified();
    await interrupted('a');
    const getPackages = mem.getPackages.bind(mem);
    jest.spyOn(mem, 'getPackages').mockImplementationOnce(async (tripId: string) => {
      w.switchTo('tok-b');
      return getPackages(tripId);
    });
    const del = jest.spyOn(mem, 'deletePackage');
    await expect(downloadPackage(mem, fakeIo('b', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(del).not.toHaveBeenCalled();
  });

  it('credential switched while an unfinished download is checked and found unreadable: it is not deleted', async () => {
    const w = await oidcVerified();
    await interrupted('a');
    jest.spyOn(crypto, 'open').mockImplementationOnce(async () => {
      w.switchTo('tok-b');
      throw new crypto.KeyMissingError('key lost');
    });
    const del = jest.spyOn(mem, 'deletePackage');
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(del).not.toHaveBeenCalled();
    expect((await mem.listAll()).map((r) => r.state)).toEqual(['staging']);
  });

  it('positive control: with the credential unchanged an unreadable active copy is still purged and re-downloaded', async () => {
    await oidcVerified();
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    jest.spyOn(crypto, 'open').mockImplementationOnce(async () => {
      throw new crypto.KeyMissingError('key lost');
    });
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).resolves.toMatchObject({ status: 'activated', repaired: true });
  });
});
