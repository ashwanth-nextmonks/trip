/**
 * WP-OFFLINE-GAPS slices 2–5: offline copies are readable only by the server-verified identity they were saved
 * under (approved access policy A–J). Synthetic data only; Jest simulation, not device evidence.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import * as SecureStore from 'expo-secure-store';
import { Alert, Text } from 'react-native';

import Layout from '../../app/_layout';
import { ApiError, OfflineError, getAuthClient, setAuthClient, type TripStatusResult } from '../api/client';
import { secureKeyValueStore, type AuthClient } from '../auth';
import { BINDING_KEY, createSession, getAccessContext, session, type AccessContext } from '../auth/session';
import { LockedCopyCard } from '../components/LockedCopyCard';
import { OfflineCopyPrompts } from '../components/OfflineCopyPrompts';
import * as offline from '../offline';
import { decideAccess } from '../offline/access';
import * as crypto from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { copyFor, currentServer, downloadPackage, listCopies, loadOfflineTrip, removeTripIfIdentity, type ServerIdentity } from '../offline/package';
import { getPrompts, publishOutcome, resetPrompts } from '../offline/prompts';
import type { StatusOf } from '../offline/reconcile';
import { OfflineTripScreen } from '../screens/OfflineTripScreen';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs, setTestAccess, testBinding } from '../test-utils/session';

jest.unmock('expo-router');

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const TITLE = 'vegas-pilot-2026';
const PRIVATE = [TITLE, '2026-10-21', '2026-10-27', 'Synthetic Canyon Lodge', '****1234', 'owner-b'];
const KEY_OF = (tripId: string) => `offline-key-v2.${tripId}`;
const me = (): ServerIdentity => currentServer();

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

async function seed(server?: Partial<ServerIdentity>, tripId = TRIP, instance?: string) {
  const io = server ? fakeIo('a', tripId, { server: { ...me(), ...server }, instance }) : fakeIo('a', tripId);
  await downloadAs(mem, io, tripId);
}
const keyStored = async (tripId = TRIP) => (await SecureStore.getItemAsync(KEY_OF(tripId))) !== null;
const settle = async () => {
  for (let i = 0; i < 6; i++) await act(async () => {});
};
/** Every visible string and accessibility label in the rendered tree. */
function renderedStrings(): string {
  const out: string[] = [];
  const walk = (n: unknown) => {
    if (n === null || n === undefined) return;
    if (typeof n === 'string') return void out.push(n);
    if (Array.isArray(n)) return n.forEach(walk);
    const node = n as { props?: Record<string, unknown>; children?: unknown };
    for (const k of ['accessibilityLabel', 'accessibilityHint', 'placeholder']) if (typeof node.props?.[k] === 'string') out.push(node.props[k] as string);
    walk(node.children);
  };
  walk(screen.toJSON());
  return out.join('\n');
}
/** Rendered text must not even contain the trip id; locked DATA carries it (needed to remove the copy). */
const expectNoPrivate = (text: string, extra: string[] = [], { tripIdAllowed = false } = {}) => {
  for (const p of [...PRIVATE, ...(tripIdAllowed ? [] : [TRIP]), ...extra]) expect(text).not.toContain(p);
};
const renderInStack = (el: () => React.JSX.Element) => renderRouter({ _layout: () => <Stack />, index: el }, { initialUrl: '/' });

beforeEach(async () => {
  mockFetch.mockReset();
  mockFetch.mockImplementation(() => new Promise(() => {}));
  resetPrompts();
  await offline.removeAllOfflineData();
});
afterEach(async () => {
  jest.restoreAllMocks();
  jest.useRealTimers();
  setTestAccess('verified');
  await act(async () => offline.removeAllOfflineData());
});

describe('decideAccess (policy A–C, H, I)', () => {
  const ctx = (over: Partial<AccessContext> = {}): AccessContext => ({ state: 'verified', generation: 1, binding: testBinding(), apiBaseUrl: testBinding().api_base_url, ...over });
  const copy = { api_base_url: testBinding().api_base_url, owner_id: testBinding().owner_id, server_instance_id: INSTANCE };

  it('A: same owner and same server (URL + instance) is allowed, verified or offline_trusted', () => {
    expect(decideAccess(copy, ctx())).toEqual({ allowed: true });
    expect(decideAccess(copy, ctx({ state: 'offline_trusted' }))).toEqual({ allowed: true });
  });
  it.each([
    ['B: different owner', { owner_id: 'owner-b' }, 'other_owner'],
    ['C: different API URL', { api_base_url: 'https://other.synthetic.invalid' }, 'other_server'],
    ['C: different instance', { server_instance_id: 'inst-other' }, 'other_server'],
    ['I: NULL owner', { owner_id: null }, 'unknown_origin'],
    ['I: NULL instance', { server_instance_id: null }, 'unknown_origin'],
    ['I: NULL URL', { api_base_url: null }, 'unknown_origin'],
  ] as const)('%s is locked', (_n, over, reason) => {
    expect(decideAccess({ ...copy, ...over }, ctx())).toEqual({ allowed: false, reason });
  });
  it.each([
    ['H: no identity', { state: 'none', binding: null }, 'no_identity'],
    ['D: signed out', { state: 'signed_out', binding: null }, 'signed_out'],
    ['G: rejected', { state: 'rejected' }, 'rejected'],
    ['binding for another API URL than this build', { apiBaseUrl: 'https://other.synthetic.invalid' }, 'no_identity'],
  ] as const)('%s locks every copy', (_n, over, reason) => {
    expect(decideAccess(copy, ctx(over as Partial<AccessContext>))).toEqual({ allowed: false, reason });
  });
});

describe('repository gating: authorization before decryption', () => {
  it('A: same owner + same server: listed readable and opens', async () => {
    await seed();
    expect((await listCopies(mem))[0]).toMatchObject({ kind: 'readable', title: TITLE });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it.each([
    ['B: different owner', { ownerId: 'owner-b' }, undefined],
    ['C: different API URL', { apiBaseUrl: 'https://other.synthetic.invalid' }, undefined],
    ['C: different instance', { serverInstanceId: 'inst-other' }, 'inst-other'],
  ])('%s: locked, crypto open never called, no private metadata in listCopies/copyFor', async (_n, server, instance) => {
    await seed(server, TRIP, instance);
    const open = jest.spyOn(crypto, 'open');
    const listed = await listCopies(mem);
    const one = await copyFor(mem, TRIP);
    const loaded = await loadOfflineTrip(mem, TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    expect(open).not.toHaveBeenCalled();
    expect(loaded).toEqual({ status: 'locked' });
    expect(listed).toEqual([{ kind: 'locked', tripId: TRIP, packageId: expect.any(String), sizeBytes: expect.any(Number) }]);
    expect(Object.keys(one!).sort()).toEqual(['kind', 'packageId', 'sizeBytes', 'tripId']);
    expect((one as { sizeBytes: number }).sizeBytes).toBeGreaterThan(0);
    expectNoPrivate(JSON.stringify([listed, one, getPrompts()]), ['inst-other', 'other.synthetic.invalid'], { tripIdAllowed: true });
  });

  it.each([
    ['NULL owner', { owner_id: null }],
    ['NULL instance', { server_instance_id: null }],
    ['NULL URL', { api_base_url: null }],
  ])('I: legacy copy with %s is locked even though the current owner equals DEV_USER', async (_n, nulls) => {
    expect(getAccessContext().binding?.owner_id).toBe('dev-traveler'); // the default development user
    await seed();
    for (const r of mem.rows.values()) Object.assign(r, nulls);
    const open = jest.spyOn(crypto, 'open');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect((await listCopies(mem))[0].kind).toBe('locked');
    expect(open).not.toHaveBeenCalled();
  });

  it('H: no established identity locks all copies', async () => {
    await seed();
    await seed(undefined, OTHER);
    setTestAccess('none');
    expect((await listCopies(mem)).map((c) => c.kind)).toEqual(['locked', 'locked']);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
  });

  it('download requires a verified identity: offline_trusted/none/rejected/signed_out throw LOCKED before anything is fetched', async () => {
    for (const state of ['offline_trusted', 'none', 'rejected', 'signed_out'] as const) {
      setTestAccess(state);
      const io = fakeIo('a', TRIP);
      const getManifest = jest.spyOn(io, 'getManifest');
      await expect(downloadPackage(mem, io, TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
      expect(getManifest).not.toHaveBeenCalled();
    }
    expect(await mem.listAll()).toEqual([]);
  });

  it('an unfinished download of another owner is neither resumed (decrypted) nor overwritten', async () => {
    const io = fakeIo('a', TRIP, { server: { ...me(), ownerId: 'owner-b' } });
    io.fail = (name) => (name === 'places' ? new TypeError('Network request failed') : null);
    await expect(downloadAs(mem, io, TRIP)).rejects.toThrow('Network request failed');
    const before = JSON.stringify([...mem.rows.values()]);
    const open = jest.spyOn(crypto, 'open');
    await expect(downloadPackage(mem, fakeIo('a', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(open).not.toHaveBeenCalled();
    expect(JSON.stringify([...mem.rows.values()])).toBe(before);
    expect((await listCopies(mem))[0].kind).toBe('locked');
  });

  it('an own interrupted download still resumes (staged rows record the verified identity)', async () => {
    const io = fakeIo('a', TRIP);
    io.fail = (name) => (name === 'bookings' ? new TypeError('Network request failed') : null);
    await expect(downloadPackage(mem, io, TRIP)).rejects.toThrow();
    expect((await mem.listAll())[0]).toMatchObject({ state: 'staging', owner_id: 'dev-traveler', server_instance_id: INSTANCE });
    expect(await downloadPackage(mem, fakeIo('a', TRIP), TRIP)).toMatchObject({ status: 'activated', resumed: 2 });
  });
});

describe('session transitions and the copies (policy D–G)', () => {
  function fakeAuth(): AuthClient {
    return { kind: 'dev', headers: async () => ({ 'X-Dev-User': 'dev-traveler' }), signIn: async () => undefined, signOut: async () => undefined, onUnauthorized: async () => undefined };
  }
  let original: AuthClient;
  beforeEach(() => {
    original = getAuthClient();
    setAuthClient(fakeAuth());
  });
  afterEach(() => setAuthClient(original));

  it('D: explicit sign-out locks synchronously and keeps files and keys', async () => {
    await seed();
    const rows = JSON.stringify([...mem.rows.values()]);
    const parts = mem.parts.size;
    const p = session.signOut();
    expect(getAccessContext().state).toBe('signed_out'); // before any await
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    await p;
    expect(JSON.stringify([...mem.rows.values()])).toBe(rows);
    expect(mem.parts.size).toBe(parts);
    expect(await keyStored()).toBe(true);
  });

  it('E: signing in again as the same owner (server verifies) unlocks', async () => {
    await seed();
    await session.signOut();
    mockFetch.mockImplementation(async () => reply({ owner_id: 'dev-traveler', server_instance_id: INSTANCE, auth_mode: 'dev' }));
    expect(await session.signIn()).toBe('verified');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('B/E: signing in as a different owner keeps the copy locked', async () => {
    await seed();
    await session.signOut();
    mockFetch.mockImplementation(async () => reply({ owner_id: 'owner-b', server_instance_id: INSTANCE, auth_mode: 'dev' }));
    expect(await session.signIn()).toBe('verified');
    expect(getAccessContext().binding?.owner_id).toBe('owner-b');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
  });

  it('F: live credential expired while offline: the saved binding keeps access', async () => {
    await seed();
    session.markExpired();
    expect(getAccessContext().state).toBe('offline_trusted');
    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    expect(await session.verify()).toBe('unreachable');
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  const coldSession = (fetchIdentity: () => Promise<unknown>) =>
    createSession({
      apiBaseUrl: testBinding().api_base_url,
      store: secureKeyValueStore,
      authClient: fakeAuth,
      fetchIdentity,
      now: () => new Date(),
      timeoutMs: 1_000,
    });

  async function persistVerifiedBinding() {
    // Start from no stored binding: a rejection persisted by an earlier test must not carry over (a background verify
    // now boots first and honours it, review M1).
    await secureKeyValueStore.del(BINDING_KEY);
    const s = coldSession(async () => ({ owner_id: 'dev-traveler', server_instance_id: INSTANCE, auth_mode: 'dev' }));
    expect(await s.verify()).toBe('verified');
  }

  it('F: offline cold start with an expired session boots from the persisted binding (fetch fails) and opens the copy', async () => {
    await seed();
    await persistVerifiedBinding();
    const cold = coldSession(() => Promise.reject(new OfflineError('Network request failed')));
    expect(await cold.boot()).toBe('offline_trusted');
    expect(await cold.verify()).toBe('unreachable');
    expect((await loadOfflineTrip(mem, TRIP, cold.getAccessContext())).status).toBe('ok');
  });

  it.each([401, 403])('G: authoritative %i after reconnect locks, persists across a cold start, keeps copy and key', async (status) => {
    await seed();
    await persistVerifiedBinding();
    const s = coldSession(() => Promise.reject(new ApiError(status, 'UNAUTHENTICATED', 'x')));
    await s.boot();
    expect(await s.verify()).toBe('rejected');
    expect((await loadOfflineTrip(mem, TRIP, s.getAccessContext())).status).toBe('locked');
    const cold = coldSession(() => Promise.reject(new OfflineError('offline')));
    expect(await cold.boot()).toBe('rejected');
    expect((await loadOfflineTrip(mem, TRIP, cold.getAccessContext())).status).toBe('locked');
    expect(await keyStored()).toBe(true);
    expect(mem.rows.size).toBe(1);
  });

  it.each([
    ['timeout', () => new Promise<never>(() => {})],
    ['transport failure', () => Promise.reject(new OfflineError('Network request failed'))],
    ['5xx', () => Promise.reject(new ApiError(502, 'HTTP_ERROR', 'x'))],
    ['malformed', async () => ({ owner: 'x' })],
  ])('G: %s after reconnect is not a rejection: access kept', async (_n, impl) => {
    jest.useFakeTimers();
    await seed();
    await persistVerifiedBinding();
    const s = coldSession(impl as () => Promise<unknown>);
    await s.boot();
    const p = s.verify();
    await jest.advanceTimersByTimeAsync(1_000);
    expect(['unreachable', 'error']).toContain(await p);
    expect(s.getAccessContext().state).toBe('offline_trusted');
    jest.useRealTimers();
    expect((await loadOfflineTrip(mem, TRIP, s.getAccessContext())).status).toBe('ok');
  });

  it('H: a missing or unreadable binding in the secure store locks all on a cold start', async () => {
    await seed();
    const cold = coldSession(() => Promise.reject(new OfflineError('offline')));
    const get = jest.spyOn(SecureStore, 'getItemAsync').mockRejectedValueOnce(new Error('keystore unavailable'));
    expect(await cold.boot()).toBe('none');
    get.mockRestore();
    expect((await listCopies(mem, cold.getAccessContext())).map((c) => c.kind)).toEqual(['locked']);
  });
});

describe('races: identity changes while work is in flight', () => {
  it('account switch during an in-flight loadOfflineTrip returns locked (decrypted text dropped)', async () => {
    await seed();
    const spy = jest.spyOn(crypto, 'open').mockImplementationOnce(async (...args) => {
      setTestAccess('verified', testBinding({ owner_id: 'owner-b' })); // switched while decrypting
      spy.mockRestore();
      return crypto.open(...args);
    });
    expect(await loadOfflineTrip(mem, TRIP)).toEqual({ status: 'locked' });
  });

  it('sign-out while listing: nothing decrypted for the previous identity is returned', async () => {
    await seed();
    const spy = jest.spyOn(crypto, 'open').mockImplementationOnce(async (...args) => {
      setTestAccess('signed_out');
      spy.mockRestore();
      return crypto.open(...args);
    });
    const listed = await listCopies(mem);
    expect(listed.map((c) => c.kind)).toEqual(['locked']);
    expectNoPrivate(JSON.stringify(listed), [], { tripIdAllowed: true });
  });

  it('account switch during an in-flight load: the screen shows nothing from the old owner', async () => {
    await seed();
    const spy = jest.spyOn(crypto, 'open').mockImplementationOnce(async (...args) => {
      setTestAccess('verified', testBinding({ owner_id: 'owner-b' }));
      spy.mockRestore();
      return crypto.open(...args);
    });
    renderInStack(() => <OfflineTripScreen tripId={TRIP} />);
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expectNoPrivate(renderedStrings());
  });

  function gate() {
    let release!: (r: TripStatusResult) => void;
    let markCalled!: () => void;
    const called = new Promise<void>((r) => (markCalled = r));
    const statusOf: StatusOf = () =>
      new Promise<TripStatusResult>((r) => {
        release = r;
        markCalled();
      });
    return { statusOf, called, release: (r: TripStatusResult) => release(r) };
  }
  const deleted: TripStatusResult = { kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: '2026-10-20T00:00:00+00:00' };

  it.each([
    ['another owner signs in', () => setTestAccess('verified', testBinding({ owner_id: 'owner-b' }))],
    ['sign-out', () => setTestAccess('signed_out')],
    ['same owner re-verified as a new generation (sign-out, sign-in)', () => setTestAccess('verified')],
  ])('account switch during reconciliation (%s) cancels the confirmed deletion (guard) and publishes nothing', async (_n, change) => {
    await seed();
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    change();
    g.release(deleted);
    const res = await run;
    expect(res?.removed).toEqual([]);
    expect(mem.rows.size).toBe(1);
    expect(await keyStored()).toBe(true);
    expect(getPrompts()).toEqual({ asks: [], notices: [] });
  });

  it('the guard runs inside the per-trip lock immediately before the purge', async () => {
    await seed();
    const guard = jest.fn(() => false);
    const row = (await mem.listAll())[0];
    expect(await removeTripIfIdentity(mem, TRIP, row, guard)).toBe('changed');
    expect(guard).toHaveBeenCalledWith(expect.objectContaining({ trip_id: TRIP, state: 'active' }));
    expect(mem.rows.size).toBe(1);
  });

  it('an "unauthorized" status answer rejects the session, deletes nothing and asks nothing', async () => {
    await seed();
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'unauthorized' }));
    expect(getAccessContext().state).toBe('rejected');
    expect(mem.rows.size).toBe(1);
    expect(getPrompts().asks).toEqual([]);
  });

  it('reconciliation runs only when verified: offline_trusted makes no status call', async () => {
    await seed();
    setTestAccess('offline_trusted');
    const statusOf = jest.fn<Promise<TripStatusResult>, [string]>(async () => deleted);
    expect(await offline.reconcileOfflineCopies([], statusOf)).toBeNull();
    expect(statusOf).not.toHaveBeenCalled();
    expect(mem.rows.size).toBe(1);
  });

  it('confirmed deletion overriding an earlier Keep still works for the verified owner', async () => {
    await seed();
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    await offline.keepCopy(getPrompts().asks[0]);
    await offline.reconcileOfflineCopies([], async () => deleted);
    expect(mem.rows.size).toBe(0);
    expect(await keyStored()).toBe(false);
  });
});

describe('locked UI: generic, no private metadata', () => {
  beforeEach(() => {
    mockFetch.mockImplementation(async (url: string) => (new URL(String(url)).pathname === '/v1/trips' ? reply([]) : new Promise(() => {})));
  });

  it.each([
    ['signed out', 'signed_out', 'Sign in to open offline copies saved on this device.'],
    ['no identity', 'none', 'Sign in to open offline copies saved on this device.'],
    ['rejected', 'rejected', 'Your session ended. Sign in again to open your offline copies.'],
    ['other owner', 'verified', 'This copy was saved by a different sign-in or server.'],
  ] as const)('direct route to a locked copy (%s) renders the generic state only', async (_n, state, message) => {
    await seed({ ownerId: 'owner-b' });
    setTestAccess(state);
    renderInStack(() => <OfflineTripScreen tripId={TRIP} />);
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(screen.getByText(message)).toBeTruthy();
    expect(screen.getByText(/^About \d+ KB on this device$/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Sign in to open locked offline copy' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Remove offline copy' })).toBeNull();
    expectNoPrivate(renderedStrings());
  });

  it('trip list "Saved on this device": locked rows show no title, dates or trip id in any text or accessibility label', async () => {
    await seed({ ownerId: 'owner-b' });
    await seed({ apiBaseUrl: 'https://other.synthetic.invalid' }, OTHER);
    renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
    await waitFor(() => expect(screen.getAllByText('Locked offline copy')).toHaveLength(2));
    await settle();
    expect(screen.getByRole('button', { name: 'Remove locked offline copy 1 from this device' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Remove locked offline copy 2 from this device' })).toBeTruthy();
    expectNoPrivate(renderedStrings(), [OTHER, 'other.synthetic.invalid']);
  });

  it('J: removing a locked copy asks first (no metadata in the dialog), then removes the copy and destroys its key', async () => {
    await seed({ ownerId: 'owner-b' });
    expect(await keyStored()).toBe(true);
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    const onRemoved = jest.fn();
    renderInStack(() => <LockedCopyCard tripId={TRIP} sizeBytes={4096} onRemoved={onRemoved} />);
    fireEvent.press(screen.getByRole('button', { name: 'Remove locked offline copy from this device' }));
    expect(mem.rows.size).toBe(1); // nothing before confirming
    const [title, message, buttons] = alert.mock.calls[0];
    expectNoPrivate(`${title}\n${message}\n${JSON.stringify(buttons?.map((b) => b.text))}`);
    await act(async () => buttons!.find((b) => b.text === 'Remove')!.onPress!());
    expect(mem.rows.size).toBe(0);
    expect(mem.parts.size).toBe(0);
    expect(await keyStored()).toBe(false);
    expect(onRemoved).toHaveBeenCalled();
  });

  it('questions about copies are not shown while copies are locked', () => {
    publishOutcome({
      asks: [{ tripId: TRIP, serverKey: 'k', reason: 'not_found', title: TITLE, startDate: null, endDate: null, host: 'h', copyHost: 'h', observedInstance: null }],
      removed: [],
      resolved: [],
    });
    setTestAccess('signed_out');
    renderInStack(() => <OfflineCopyPrompts />);
    expect(screen.queryByText(new RegExp(TITLE))).toBeNull();
  });
});

describe('teardown: previously decrypted content is cleared on sign-out (real root layout)', () => {
  let original: AuthClient;
  beforeEach(() => {
    original = getAuthClient();
    setAuthClient({ kind: 'dev', headers: async () => ({ 'X-Dev-User': 'dev-traveler' }), signIn: async () => undefined, signOut: async () => undefined, onUnauthorized: async () => undefined });
    // GET /v1/session confirms the same identity; everything else stays pending.
    mockFetch.mockImplementation(async (url: string) =>
      new URL(String(url)).pathname === '/v1/session' ? reply({ owner_id: 'dev-traveler', server_instance_id: INSTANCE, auth_mode: 'dev' }) : new Promise(() => {}),
    );
  });
  afterEach(() => setAuthClient(original));

  it('render the copy, sign out: the old title is gone, prompts cleared, cached keys dropped, back at the root', async () => {
    await seed();
    // Startup housekeeping is not under test here (it only removes orphaned parts and legacy snapshots).
    jest.spyOn(offline, 'startupHousekeeping').mockResolvedValue();
    // The real layout declares every app route; this test provides only two of them. Other warnings still print.
    const warn = console.warn;
    jest.spyOn(console, 'warn').mockImplementation((m: unknown, ...rest: unknown[]) => {
      if (!String(m).startsWith('[Layout children]')) warn(m, ...rest);
    });
    const forget = jest.spyOn(crypto, 'forgetCachedKeys');
    renderRouter(
      {
        _layout: Layout,
        index: () => <Text>Home stub</Text>,
        'trip/[tripId]/offline': () => <OfflineTripScreen tripId={TRIP} />,
      },
      { initialUrl: `/trip/${TRIP}/offline` },
    );
    await waitFor(() => expect(screen.getByText(TITLE)).toBeTruthy());
    act(() => publishOutcome({ asks: [], removed: [{ tripId: OTHER, title: 'Other synthetic trip' }], resolved: [] }));
    await act(async () => session.signOut());
    await settle();
    expect(screen.queryByText(TITLE)).toBeNull();
    expectNoPrivate(renderedStrings());
    expect(getPrompts()).toEqual({ asks: [], notices: [] });
    expect(forget).toHaveBeenCalled();
    expect(screen.getByText('Home stub')).toBeTruthy();
  });
});
