/**
 * Independent adversarial QA for WP-OFFLINE-GAPS (offline access binding, account switching, retention).
 * Synthetic identities and data only. Jest simulation (in-memory store, mocked secure store): NOT device evidence.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import * as SecureStore from 'expo-secure-store';
import { AccessibilityInfo, Alert, Text } from 'react-native';

import Layout from '../../app/_layout';
import OfflineRoute from '../../app/trip/[tripId]/offline';
import { ApiError, OfflineError, getAuthClient, setAuthClient } from '../api/client';
import { DevAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, createSession, getAccessContext, session, type SessionDeps } from '../auth/session';
import { RECOVERY_FAILED_TEXT } from '../components/LockedCopyCard';
import { OfflinePanel } from '../components/OfflinePanel';
import { resetRetentionAnnouncements } from '../components/RetentionAdviceCard';
import * as offline from '../offline';
import { decideAccess } from '../offline/access';
import * as crypto from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { downloadPackage, listCopies, loadOfflineTrip, recoverLegacyPackage, type ServerIdentity } from '../offline/package';
import { getPrompts, resetPrompts } from '../offline/prompts';
import type { CopyIdentity } from '../offline/types';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs, setTestAccess, testBinding } from '../test-utils/session';

jest.unmock('expo-router');

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const TITLE = 'vegas-pilot-2026';
const THIRD = '5c4d3e2f-1a0b-4c9d-8e7f-6a5b4c3d2e1f';
const BASE = testBinding().api_base_url;
/** Everything private about a copy, plus identifiers that must never be shown for a locked copy. */
const PRIVATE = [TITLE, '2026-10-21', '2026-10-27', '2025-01-01', 'Synthetic Canyon Lodge', '****1234', 'Kanab', 'Hoover Dam', 'ABC123456', 'owner-b', 'inst-other', 'other.synthetic.invalid'];
const KEY_OF = (tripId: string) => `offline-key-v2.${tripId}`;
const keyStored = async (tripId = TRIP) => (await SecureStore.getItemAsync(KEY_OF(tripId))) !== null;
const rowsJson = () => JSON.stringify([...mem.rows.values()]);

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) });
const pathOf = (url: unknown) => new URL(String(url)).pathname;

async function seed(server?: Partial<ServerIdentity>, tripId = TRIP, opts: { instance?: string; endDate?: string } = {}) {
  const me = { apiBaseUrl: BASE, ownerId: testBinding().owner_id, serverInstanceId: INSTANCE };
  const io = server ? fakeIo('a', tripId, { server: { ...me, ...server }, instance: opts.instance }) : fakeIo('a', tripId);
  if (opts.endDate) io.current.manifest.trip_end_date = opts.endDate;
  await downloadAs(mem, io, tripId);
}
const ALL_NULL: CopyIdentity = { api_base_url: null, owner_id: null, server_instance_id: null };
async function seedLegacy(tripId = TRIP) {
  const io = fakeIo('a', tripId);
  await downloadPackage(mem, io, tripId);
  for (const r of mem.rows.values()) if (r.trip_id === tripId) Object.assign(r, ALL_NULL);
  return io.current.manifest;
}

const settle = async () => {
  for (let i = 0; i < 8; i++) await act(async () => {});
};
/** Every visible string, accessibility label, hint and placeholder in the rendered tree. */
function renderedStrings(): string {
  const out: string[] = [];
  const walk = (n: unknown) => {
    if (n === null || n === undefined) return;
    if (typeof n === 'string') return void out.push(n);
    if (Array.isArray(n)) return n.forEach(walk);
    const node = n as { props?: Record<string, unknown>; children?: unknown };
    for (const k of ['accessibilityLabel', 'accessibilityHint', 'placeholder', 'accessibilityValue', 'testID']) {
      const v = node.props?.[k];
      if (typeof v === 'string') out.push(v);
      else if (v && typeof v === 'object') out.push(JSON.stringify(v));
    }
    walk(node.children);
  };
  walk(screen.toJSON());
  return out.join('\n');
}
const expectNoPrivate = (text: string, extra: string[] = []) => {
  for (const p of [...PRIVATE, ...extra]) expect(text).not.toContain(p);
};

function fakeClient(user: { id: string | null }): AuthClient & { onUnauthorized: jest.Mock } {
  return {
    kind: 'dev',
    headers: async (): Promise<Record<string, string>> => (user.id ? { 'X-Dev-User': user.id } : {}),
    signIn: async () => undefined,
    signOut: async () => {
      user.id = null;
    },
    onUnauthorized: jest.fn(async () => undefined),
  };
}

function memKv(): KeyValueStore & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return { map, get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

let originalClient: AuthClient;
beforeEach(async () => {
  originalClient = getAuthClient();
  mockFetch.mockReset();
  mockFetch.mockImplementation(() => new Promise(() => {}));
  resetPrompts();
  resetRetentionAnnouncements();
  await offline.removeAllOfflineData();
});
afterEach(async () => {
  jest.restoreAllMocks();
  jest.useRealTimers();
  setAuthClient(originalClient);
  setTestAccess('verified');
  await act(async () => offline.removeAllOfflineData());
});

describe('QA: API base URL namespace (trailing slash, case, look-alike hosts)', () => {
  const HOST = 'https://api.synthetic.invalid';
  const sessionFor = (apiBaseUrl: string, store: KeyValueStore, fetchIdentity: SessionDeps['fetchIdentity'] = () => Promise.reject(new OfflineError('offline'))) =>
    createSession({ apiBaseUrl, store, authClient: () => fakeClient({ id: 'user-a' }), fetchIdentity, now: () => new Date('2026-10-22T08:00:00Z'), timeoutMs: 1_000 });

  it.each([`${HOST}/`, `${HOST}//`, `${HOST}///`])('build URL %p (trailing slashes) boots the binding saved without them and stays offline_trusted', async (url) => {
    const kv = memKv();
    kv.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: HOST, owner_id: 'user-a' })));
    const s = sessionFor(url, kv);
    expect(await s.boot()).toBe('offline_trusted');
    expect(s.getAccessContext().apiBaseUrl).toBe(HOST);
    expect(decideAccess({ api_base_url: HOST, owner_id: 'user-a', server_instance_id: INSTANCE }, s.getAccessContext())).toEqual({ allowed: true });
  });

  it.each([
    ['scheme/host case variant', 'HTTPS://API.synthetic.invalid'],
    ['extra path segment', `${HOST}/v1`],
    ['look-alike host suffix', `${HOST}.evil`],
    ['plain http', 'http://api.synthetic.invalid'],
    ['other port', `${HOST}:8443`],
  ])('a binding saved for another URL form (%s) is not trusted at boot: none, every copy locked (fail closed)', async (_n, url) => {
    const kv = memKv();
    kv.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: HOST, owner_id: 'user-a' })));
    const s = sessionFor(url, kv);
    expect(await s.boot()).toBe('none');
    expect(decideAccess({ api_base_url: HOST, owner_id: 'user-a', server_instance_id: INSTANCE }, s.getAccessContext()).allowed).toBe(false);
  });

  it('a hand-edited binding whose URL keeps a trailing slash never matches the normalised build URL (no partial normalisation)', async () => {
    const kv = memKv();
    kv.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: `${HOST}/`, owner_id: 'user-a' })));
    expect(await sessionFor(HOST, kv).boot()).toBe('none');
  });

  it('a copy recorded with a trailing-slash or differently cased URL is locked as another server, never adopted', () => {
    const ctx = { state: 'verified' as const, binding: testBinding({ api_base_url: HOST }), apiBaseUrl: HOST };
    for (const u of [`${HOST}/`, 'HTTPS://API.synthetic.invalid', `${HOST}.evil`]) {
      expect(decideAccess({ api_base_url: u, owner_id: testBinding().owner_id, server_instance_id: INSTANCE }, ctx)).toEqual({ allowed: false, reason: 'other_server' });
    }
  });

  it('binding for a different API URL at boot: locked; verifying against this URL stores a new binding and the other-URL copy stays locked', async () => {
    await seed({ apiBaseUrl: 'https://other.synthetic.invalid' }, TRIP);
    const kv = memKv();
    kv.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: 'https://other.synthetic.invalid' })));
    const s = sessionFor(BASE, kv, async () => ({ owner_id: testBinding().owner_id, server_instance_id: INSTANCE, auth_mode: 'dev' }));
    expect(await s.boot()).toBe('none');
    expect((await loadOfflineTrip(mem, TRIP, s.getAccessContext())).status).toBe('locked');
    expect(await s.verify()).toBe('verified');
    expect(JSON.parse(kv.map.get(BINDING_KEY)!).api_base_url).toBe(BASE);
    const open = jest.spyOn(crypto, 'open');
    expect((await loadOfflineTrip(mem, TRIP, s.getAccessContext())).status).toBe('locked');
    expect(await listCopies(mem, s.getAccessContext())).toEqual([{ kind: 'locked', tripId: TRIP, packageId: expect.any(String), sizeBytes: expect.any(Number) }]);
    expect(open).not.toHaveBeenCalled();
  });
});

describe('QA: authoritative rejection survives cold starts', () => {
  it('401 -> rejected; offline cold start stays rejected; transport failure does not unlock; same owner signs in -> readable, and the next cold start is offline_trusted', async () => {
    await seed();
    const kv = memKv();
    const user = { id: 'dev-traveler' as string | null };
    let mode: 'online' | 'offline' | 'reject' = 'online';
    const deps: SessionDeps = {
      apiBaseUrl: BASE,
      store: kv,
      authClient: () => ({ ...fakeClient(user), signIn: async () => void (user.id = 'dev-traveler') }),
      fetchIdentity: async () => {
        if (mode === 'offline') throw new OfflineError('Network request failed');
        if (mode === 'reject' || !user.id) throw new ApiError(401, 'UNAUTHENTICATED', 'x');
        return { owner_id: user.id, server_instance_id: INSTANCE, auth_mode: 'dev' };
      },
      now: () => new Date(),
      timeoutMs: 1_000,
    };
    const s = createSession(deps);
    expect(await s.verify()).toBe('verified');
    mode = 'reject';
    expect(await s.verify()).toBe('rejected');

    mode = 'offline';
    const cold = createSession(deps);
    expect(await cold.boot()).toBe('rejected');
    expect(await cold.verify()).toBe('unreachable');
    expect(await cold.signIn()).toBe('unreachable'); // an offline sign-in attempt cannot lift a rejection
    expect(cold.getAccessContext().state).toBe('rejected');
    expect((await loadOfflineTrip(mem, TRIP, cold.getAccessContext())).status).toBe('locked');
    expect(await keyStored()).toBe(true);
    expect(mem.rows.size).toBe(1);

    mode = 'online';
    expect(await cold.signIn()).toBe('verified');
    expect((await loadOfflineTrip(mem, TRIP, cold.getAccessContext())).status).toBe('ok');
    mode = 'offline';
    const again = createSession(deps);
    expect(await again.boot()).toBe('offline_trusted');
    expect((await loadOfflineTrip(mem, TRIP, again.getAccessContext())).status).toBe('ok');
  });

  it('OIDC-shaped client: a 401 clears only the rejected token, the rejection is persisted, and a later online check with no token stays rejected', async () => {
    await seed();
    let token: string | null = 't-1';
    const client: AuthClient & { onUnauthorized: jest.Mock } = {
      kind: 'oidc',
      headers: async (): Promise<Record<string, string>> => (token ? { Authorization: `Bearer ${token}` } : {}),
      signIn: async () => undefined,
      signOut: async () => void (token = null),
      onUnauthorized: jest.fn(async (sent: Record<string, string>) => {
        if (sent.Authorization === `Bearer ${token}`) token = null;
      }),
    };
    setAuthClient(client);
    mockFetch.mockImplementation(async (url: string) =>
      pathOf(url) === '/v1/session' ? reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401) : new Promise(() => {}),
    );
    expect(await session.verify()).toBe('rejected');
    expect(client.onUnauthorized).toHaveBeenCalledWith({ Authorization: 'Bearer t-1' });
    expect(token).toBeNull();
    const stored = await SecureStore.getItemAsync(BINDING_KEY);
    expect(JSON.parse(stored!)).toMatchObject({ status: 'rejected' });
    expect(stored).not.toMatch(/Bearer|t-1|token/i);
    expect(await session.verify()).toBe('rejected'); // foreground re-check without a token
    expect(getAccessContext().state).toBe('rejected');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect(await keyStored()).toBe(true);
  });
});

describe('QA: sign-out / account switch while work is in flight', () => {
  function gatedPart(io: ReturnType<typeof fakeIo>) {
    let release!: () => void;
    let markStarted!: () => void;
    const started = new Promise<void>((r) => (markStarted = r));
    const gate = new Promise<void>((r) => (release = r));
    let first = true;
    io.onPart = async () => {
      if (!first) return;
      first = false;
      markStarted();
      await gate;
    };
    return { started, release: () => release() };
  }

  beforeEach(() => setAuthClient(fakeClient({ id: 'dev-traveler' })));

  it('sign-out while a first download is in flight: refused (LOCKED), never activated, nothing readable; the same owner later resumes it', async () => {
    const io = fakeIo('a', TRIP);
    const g = gatedPart(io);
    const run = downloadPackage(mem, io, TRIP);
    await g.started;
    const out = session.signOut();
    g.release();
    await expect(run).rejects.toMatchObject({ code: 'LOCKED' });
    await out;
    expect((await mem.listAll()).every((r) => r.state === 'staging')).toBe(true);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('none');
    expect((await listCopies(mem)).map((c) => c.kind)).toEqual(['locked']);
    setTestAccess('verified'); // same owner verified again (new generation)
    expect(await downloadPackage(mem, fakeIo('a', TRIP), TRIP)).toMatchObject({ status: 'activated' });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('account switch while a refresh to new content is in flight: the working copy is untouched and the new package never activates', async () => {
    await seed();
    const before = (await mem.listAll()).find((r) => r.state === 'active')!.package_id;
    const io = fakeIo('b', TRIP);
    const g = gatedPart(io);
    const run = downloadPackage(mem, io, TRIP);
    await g.started;
    setTestAccess('verified', testBinding({ owner_id: 'owner-b' }));
    g.release();
    await expect(run).rejects.toMatchObject({ code: 'LOCKED' });
    expect((await mem.listAll()).find((r) => r.state === 'active')!.package_id).toBe(before);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked'); // owner-b
    setTestAccess('verified');
    const back = await loadOfflineTrip(mem, TRIP);
    expect(back.status).toBe('ok');
    expect(JSON.stringify(back)).toContain('Day note a');
    expect(await keyStored()).toBe(true);
  });

  it('A -> B -> A during legacy recovery (same identity at the end) still aborts: the generation, not the owner, is compared', async () => {
    const manifest = await seedLegacy();
    const before = rowsJson();
    const res = await recoverLegacyPackage(mem, TRIP, async () => {
      setTestAccess('verified', testBinding({ owner_id: 'owner-b' }));
      setTestAccess('verified');
      return manifest;
    });
    expect(res).toEqual({ status: 'not_recovered', reason: 'identity_changed' });
    expect(rowsJson()).toBe(before);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
  });

  it('sign-out during legacy recovery from the trip list: nothing bound, generic locked state, no title', async () => {
    const manifest = await seedLegacy();
    const before = rowsJson();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    mockFetch.mockImplementation(async (url: string) => {
      const p = pathOf(url);
      if (p === '/v1/trips') return reply([]);
      if (p.endsWith('/offline-package')) {
        await gate;
        return reply(manifest);
      }
      return new Promise(() => {});
    });
    renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
    const button = await screen.findByRole('button', { name: 'Check if locked offline copy 1 is mine' });
    fireEvent.press(button);
    await settle();
    await act(async () => session.signOut());
    await act(async () => release());
    await settle();
    expect(rowsJson()).toBe(before);
    expect(screen.queryByText(TITLE)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Check if locked offline copy 1 is mine' })).toBeNull();
    expectNoPrivate(renderedStrings(), [TRIP]);
  });

  it('a stale 401 from a trip-status check sent as the previous owner does not lock the new owner, removes nothing and asks nothing', async () => {
    await seed();
    const user = { id: 'dev-traveler' as string | null };
    const client = fakeClient(user);
    setAuthClient(client);
    let release!: () => void;
    let markCalled!: () => void;
    const called = new Promise<void>((r) => (markCalled = r));
    const gate = new Promise<void>((r) => (release = r));
    mockFetch.mockImplementation(async (url: string) => {
      if (pathOf(url).endsWith('/status')) {
        markCalled();
        await gate;
        return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
      }
      return new Promise(() => {});
    });
    const run = offline.reconcileOfflineCopies([]);
    await called;
    user.id = 'owner-b';
    setTestAccess('verified', testBinding({ owner_id: 'owner-b' }));
    release();
    await run;
    expect(client.onUnauthorized).not.toHaveBeenCalled();
    expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: 'owner-b' } });
    expect(mem.rows.size).toBe(1);
    expect(await keyStored()).toBe(true);
    expect(getPrompts()).toEqual({ asks: [], notices: [] });
  });

  it('removing a locked copy while its trip has a download running is refused (BUSY) and leaves rows and key consistent', async () => {
    await seed({ ownerId: 'owner-b' }, OTHER);
    const io = fakeIo('a', TRIP);
    const g = gatedPart(io);
    const run = downloadPackage(mem, io, TRIP);
    await g.started;
    await expect(offline.removeTripOffline(TRIP)).rejects.toMatchObject({ code: 'BUSY' });
    await offline.removeTripOffline(OTHER); // another trip's locked copy is independent
    expect(await keyStored(OTHER)).toBe(false);
    g.release();
    await expect(run).resolves.toMatchObject({ status: 'activated' });
    expect(await keyStored(TRIP)).toBe(true);
  });
});

describe('QA: offline sign-in attempts never unlock another owner’s copies', () => {
  function devWorld() {
    const kv = memKv();
    const dev = new DevAuthClient('dev-traveler', kv);
    const net = { online: true };
    const deps: SessionDeps = {
      apiBaseUrl: BASE,
      store: kv,
      authClient: () => dev,
      // The (fake) server echoes the development user, as AUTH_MODE=dev does.
      fetchIdentity: async () => {
        if (!net.online) throw new OfflineError('Network request failed');
        const h = await dev.headers();
        if (!h['X-Dev-User']) throw new ApiError(401, 'UNAUTHENTICATED', 'x');
        return { owner_id: h['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' };
      },
      now: () => new Date(),
      timeoutMs: 1_000,
    };
    return { kv, dev, net, deps, s: createSession(deps) };
  }

  it('signed out, then "sign in as owner-b" while offline: unreachable, state none, both owners’ copies locked, and a cold start stays locked', async () => {
    await seed(); // dev-traveler
    await seed({ ownerId: 'owner-b' }, OTHER);
    const w = devWorld();
    expect(await w.s.verify()).toBe('verified');
    await w.s.signOut();
    w.net.online = false;
    w.dev.selectUser('owner-b');
    expect(await w.s.signIn()).toBe('unreachable');
    expect(w.s.getAccessContext()).toMatchObject({ state: 'none', binding: null });
    const open = jest.spyOn(crypto, 'open');
    expect((await listCopies(mem, w.s.getAccessContext())).map((c) => c.kind)).toEqual(['locked', 'locked']);
    expect(open).not.toHaveBeenCalled();
    expect(w.kv.map.has(BINDING_KEY)).toBe(false);
    const cold = createSession(w.deps);
    // Review round 2 (L-b): the signed-out marker stays until the new sign-in is verified, so the cold start is
    // `signed_out` (was `none`). Locked either way.
    expect(await cold.boot()).toBe('signed_out');
    expect((await listCopies(mem, cold.getAccessContext())).map((c) => c.kind)).toEqual(['locked', 'locked']);
  });

  it('offline_trusted as dev-traveler, then "sign in as owner-b" offline: owner-b’s copy stays locked and no binding for owner-b is stored', async () => {
    await seed({ ownerId: 'owner-b' }, OTHER);
    const w = devWorld();
    expect(await w.s.verify()).toBe('verified');
    w.s.markExpired();
    w.net.online = false;
    w.dev.selectUser('owner-b');
    expect(await w.s.signIn()).toBe('unreachable');
    expect(w.s.getAccessContext().binding?.owner_id).not.toBe('owner-b');
    expect((await loadOfflineTrip(mem, OTHER, w.s.getAccessContext())).status).toBe('locked');
    // Review H1: the previous owner's binding is made unusable (deleted) before owner-b is persisted.
    expect(w.kv.map.has(BINDING_KEY)).toBe(false);
    expect(w.kv.map.get(BINDING_KEY) ?? '').not.toContain('owner-b');
    const cold = createSession(w.deps);
    await cold.boot();
    expect((await loadOfflineTrip(mem, OTHER, cold.getAccessContext())).status).toBe('locked');
  });

  it('the development user chosen in the UI is never the owner: only the server’s answer is bound', async () => {
    const kv = memKv();
    const dev = new DevAuthClient('dev-traveler', kv);
    const s = createSession({
      apiBaseUrl: BASE, store: kv, authClient: () => dev,
      fetchIdentity: async () => ({ owner_id: 'server-mapped-id-1', server_instance_id: INSTANCE, auth_mode: 'dev' }),
      now: () => new Date(), timeoutMs: 1_000,
    });
    dev.selectUser('owner-b');
    expect(await s.signIn()).toBe('verified');
    expect(s.getAccessContext().binding?.owner_id).toBe('server-mapped-id-1');
    expect(kv.map.get(BINDING_KEY)).not.toContain('owner-b');
  });
});

describe('QA: deep links to /trip/<id>/offline through the real root layout', () => {
  beforeEach(() => {
    jest.spyOn(offline, 'startupHousekeeping').mockResolvedValue();
    const warn = console.warn;
    jest.spyOn(console, 'warn').mockImplementation((m: unknown, ...rest: unknown[]) => {
      if (!String(m).startsWith('[Layout children]')) warn(m, ...rest);
    });
    setAuthClient(fakeClient({ id: 'dev-traveler' }));
  });
  const routes = () => ({
    _layout: Layout,
    index: () => <Text>Home stub</Text>,
    'trip/[tripId]/offline': OfflineRoute, // the real route file (route params parsed by routeId)
  });
  const offlineNetwork = () => mockFetch.mockImplementation(async () => {
    throw new TypeError('Network request failed');
  });

  it.each([
    ['no identity', () => setTestAccess('none'), 'Sign in to open offline copies saved on this device.'],
    ['signed out', () => setTestAccess('signed_out'), 'Sign in to open offline copies saved on this device.'],
    ['rejected', () => setTestAccess('rejected'), 'Your session ended. Sign in again to open your offline copies.'],
    ['verified as another owner', () => setTestAccess('verified', testBinding({ owner_id: 'owner-b' })), 'This copy was saved by a different sign-in or server.'],
    ['offline_trusted as another owner', () => setTestAccess('offline_trusted', testBinding({ owner_id: 'owner-b' })), 'This copy was saved by a different sign-in or server.'],
  ])('%s: the deep link renders only the generic locked state; nothing is decrypted', async (_n, arrange, message) => {
    await seed();
    arrange();
    offlineNetwork();
    const open = jest.spyOn(crypto, 'open');
    renderRouter(routes(), { initialUrl: `/trip/${TRIP}/offline` });
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(screen.getByText(message)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Remove offline copy' })).toBeNull();
    expect(open).not.toHaveBeenCalled();
    expectNoPrivate(renderedStrings(), [TRIP, 'dev-traveler']);
  });

  it('opened as the saved owner (offline_trusted), then the server verifies a DIFFERENT owner: the screen is torn down to the root, nothing private remains', async () => {
    await seed();
    setTestAccess('offline_trusted');
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    mockFetch.mockImplementation(async (url: string) => {
      if (pathOf(url) !== '/v1/session') return new Promise(() => {});
      await gate;
      return reply({ owner_id: 'owner-b', server_instance_id: INSTANCE, auth_mode: 'dev' });
    });
    renderRouter(routes(), { initialUrl: `/trip/${TRIP}/offline` });
    await waitFor(() => expect(screen.getByText(TITLE)).toBeTruthy());
    await act(async () => release());
    await settle();
    expect(getAccessContext().binding?.owner_id).toBe('owner-b');
    expect(screen.getByText('Home stub')).toBeTruthy();
    expectNoPrivate(renderedStrings(), [TRIP]);
    expect(mem.rows.size).toBe(1);
    expect(await keyStored()).toBe(true);
  });
});

describe('QA: accessibility labels and announcements on every locked / retention surface', () => {
  const LONG_AGO = '2025-01-01';

  it('trip list with an other-owner, other-server and other-instance copy (all ended long ago): no private text, label, hint or announcement; no storage suggestion', async () => {
    const announce = jest.spyOn(AccessibilityInfo, 'announceForAccessibility');
    await seed({ ownerId: 'owner-b' }, TRIP, { endDate: LONG_AGO });
    await seed({ apiBaseUrl: 'https://other.synthetic.invalid' }, OTHER, { endDate: LONG_AGO });
    await seed({ serverInstanceId: 'inst-other' }, THIRD, { instance: 'inst-other', endDate: LONG_AGO });
    mockFetch.mockImplementation(async (url: string) => (pathOf(url) === '/v1/trips' ? reply([]) : new Promise(() => {})));
    const open = jest.spyOn(crypto, 'open');
    renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
    await waitFor(() => expect(screen.getAllByText('Locked offline copy')).toHaveLength(3));
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(screen.queryByText('Storage suggestion')).toBeNull();
    expectNoPrivate(renderedStrings(), [TRIP, OTHER, THIRD]);
    expectNoPrivate(JSON.stringify(announce.mock.calls), [TRIP, OTHER, THIRD]);
    for (const i of [1, 2, 3]) expect(screen.getByRole('button', { name: `Remove locked offline copy ${i} from this device` })).toBeTruthy();
  });

  it('legacy copy offered "Check if this copy is mine": labels are generic before and after a failed check', async () => {
    await seedLegacy();
    mockFetch.mockImplementation(async (url: string) => {
      const p = pathOf(url);
      if (p === '/v1/trips') return reply([]);
      if (p.endsWith('/offline-package')) return reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'x' } }, 404);
      return new Promise(() => {});
    });
    renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
    const button = await screen.findByRole('button', { name: 'Check if locked offline copy 1 is mine' });
    expectNoPrivate(renderedStrings(), [TRIP]);
    await act(async () => fireEvent.press(button));
    await waitFor(() => expect(screen.getByText(RECOVERY_FAILED_TEXT)).toBeTruthy());
    expectNoPrivate(renderedStrings(), [TRIP]);
  });

  it('OfflinePanel on the trip screen for a locked copy: generic card, download disabled, no private text or label', async () => {
    await seed({ ownerId: 'owner-b' });
    const open = jest.spyOn(crypto, 'open');
    renderRouter({ _layout: () => <Stack />, index: () => <OfflinePanel tripId={TRIP} online /> }, { initialUrl: '/' });
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(open).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Download trip for offline use' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Remove offline copy' })).toBeNull();
    expectNoPrivate(renderedStrings(), [TRIP]);
  });

  it('retention: sign-out while the suggestion for an old copy is shown removes title, buttons and labels and announces nothing more', async () => {
    const announce = jest.spyOn(AccessibilityInfo, 'announceForAccessibility');
    await seed(undefined, TRIP, { endDate: LONG_AGO });
    setAuthClient(fakeClient({ id: 'dev-traveler' }));
    mockFetch.mockImplementation(async (url: string) => (pathOf(url) === '/v1/trips' ? reply([]) : new Promise(() => {})));
    renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
    await screen.findByRole('button', { name: `Keep the offline copy of ${TITLE}` });
    await settle();
    const before = announce.mock.calls.length;
    await act(async () => session.signOut());
    await settle();
    expect(screen.queryByText('Storage suggestion')).toBeNull();
    expect(screen.getByText('Locked offline copy')).toBeTruthy();
    expectNoPrivate(renderedStrings(), [TRIP]);
    expect(announce.mock.calls.length).toBe(before);
    expect(mem.rows.size).toBe(1);
    expect(await keyStored()).toBe(true);
  });

  it('retention Remove confirmed only after the copy became locked: removes this device’s copy and key (policy J), no server DELETE, nothing private re-rendered', async () => {
    await seed(undefined, TRIP, { endDate: LONG_AGO });
    setAuthClient(fakeClient({ id: 'dev-traveler' }));
    mockFetch.mockImplementation(async (url: string) => (pathOf(url) === '/v1/trips' ? reply([]) : new Promise(() => {})));
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
    fireEvent.press(await screen.findByRole('button', { name: `Remove the offline copy of ${TITLE}` }));
    const [, , buttons] = alert.mock.calls[0];
    await act(async () => session.signOut());
    await settle();
    await act(async () => buttons!.find((b) => b.text === 'Remove from this device')!.onPress!());
    await settle();
    expect(mem.rows.size).toBe(0);
    expect(await keyStored()).toBe(false);
    expect(mockFetch.mock.calls.filter(([, init]) => (init as { method?: string } | undefined)?.method === 'DELETE')).toEqual([]);
    expectNoPrivate(renderedStrings(), [TRIP]);
  });
});

describe('QA: retention and tombstones never delete on age, 404 or a foreign instance', () => {
  const DAY = 86_400_000;
  const iso = (d: Date) => d.toISOString().slice(0, 10);

  it.each([
    ['404 (tombstone expired and purged)', { kind: 'not_found' as const }],
    ['"deleted" from another server instance (rebuilt database)', { kind: 'deleted' as const, serverInstanceId: 'inst-other', deletedAt: '2026-11-01T00:00:00+00:00' }],
    ['401', { kind: 'unauthorized' as const }],
    ['timeout / unreachable', { kind: 'unreachable' as const }],
  ])('a 500-day-old trip with a retention Keep: %s keeps the copy and key', async (_n, status) => {
    await seed(undefined, TRIP, { endDate: iso(new Date(Date.now() - 500 * DAY)) });
    const pkg = (await mem.listAll())[0].package_id;
    await offline.chooseRetention({ tripId: TRIP, packageId: pkg }, 'keep');
    await offline.startupHousekeeping(new Date(Date.now() + 1000 * DAY));
    await offline.reconcileOfflineCopies([], async () => status);
    expect(mem.rows.size).toBe(1);
    expect(await keyStored()).toBe(true);
  });

  it('a locked copy whose trip ended 500 days ago survives housekeeping and is never suggested or asked about', async () => {
    await seed({ ownerId: 'owner-b' }, TRIP, { endDate: iso(new Date(Date.now() - 500 * DAY)) });
    await offline.startupHousekeeping(new Date(Date.now() + 1000 * DAY));
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: '2026-11-01T00:00:00+00:00' }));
    expect(mem.rows.size).toBe(1);
    expect(await keyStored()).toBe(true);
    expect(getPrompts()).toEqual({ asks: [], notices: [] });
  });
});
