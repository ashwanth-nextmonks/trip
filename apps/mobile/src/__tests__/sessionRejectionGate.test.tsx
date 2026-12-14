/**
 * WP-OFFLINE-FINAL-CLOSURE: an authoritative session rejection invalidates ALL private application state, not only
 * the offline copies. Reproduces the original D2 observation (GET /v1/session rejected while GET /v1/trips keeps
 * answering 200) and the cases around it (A-G). Each test was run red on the code before the fix.
 * Synthetic identities and data only. Jest simulation (in-memory store, mocked secure store): NOT device evidence.
 */
import { act, fireEvent, render, screen } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';
import { Alert } from 'react-native';

import { OfflineError, SessionLockedError, api, getAuthClient, setAuthClient } from '../api/client';
import { DevAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, createSession, getAccessContext, session } from '../auth/session';
import * as offline from '../offline';
import type { memoryStore } from '../offline/memoryStore';
import { downloadPackage, listCopies, loadOfflineTrip } from '../offline/package';
import { resetPrompts } from '../offline/prompts';
import { ConsentScreen } from '../screens/ConsentScreen';
import { DraftScreen } from '../screens/DraftScreen';
import { HistoryScreen } from '../screens/HistoryScreen';
import { SourceScreen } from '../screens/SourceScreen';
import { TravelersScreen } from '../screens/TravelersScreen';
import { TripListScreen } from '../screens/TripListScreen';
import { TripOverviewScreen } from '../screens/TripOverviewScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs, testBinding } from '../test-utils/session';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const A = testBinding().owner_id;
const SECRET = 'Private trip title 7f3a';
const VERSION = '0b1c2d3e-4f5a-4b6c-8d7e-9f0a1b2c3d4e';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body, text: async () => JSON.stringify(body) });
const pathOf = (url: unknown) => new URL(String(url)).pathname;
const tripBody = { id: TRIP, title: SECRET, start_date: '2026-10-21', end_date: '2026-10-27', published_version_id: null, imported_version_id: null, open_draft_ids: [] };

function memKv(): KeyValueStore & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return { map, get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

type SessionMode = 'ok' | '401' | 'revoked' | 'offline';

/**
 * The fault-injection server of the native D2 run: GET /v1/session follows `mode`, every other /v1/ route keeps
 * answering 200 with private data (the inconsistent-session case) unless `trips` says otherwise.
 */
async function world() {
  const kv = memKv();
  const dev = new DevAuthClient(A, kv);
  setAuthClient(dev);
  const net = { session: 'ok' as SessionMode, trips: 'ok' as 'ok' | 'forbidden' | 'offline' };
  const privateCalls: string[] = [];
  mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
    const p = pathOf(url);
    if (p === '/v1/session') {
      if (net.session === 'offline') throw new TypeError('Network request failed');
      if (net.session === '401') return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
      if (net.session === 'revoked') return reply({ detail: { code: 'SESSION_REVOKED', message: 'x' } }, 403);
      return reply({ owner_id: init.headers['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' });
    }
    privateCalls.push(p);
    if (net.trips === 'offline') throw new TypeError('Network request failed');
    if (net.trips === 'forbidden') return reply({ detail: { code: 'FORBIDDEN', message: 'Not allowed for this trip' } }, 403);
    if (p === '/v1/trips') return reply([tripBody]);
    if (p === `/v1/trips/${TRIP}`) return reply({ ...tripBody, bookings: [] });
    return reply([]);
  });
  session.forceForTests('none', null);
  expect(await session.verify()).toBe('verified');
  return { kv, dev, net, privateCalls };
}

const settle = async () => {
  for (let i = 0; i < 10; i++) await act(async () => {});
};
const keyStored = async (tripId: string) => (await SecureStore.getItemAsync(`offline-key-v2.${tripId}`)) !== null;

let originalClient: AuthClient;
beforeEach(async () => {
  originalClient = getAuthClient();
  mockFetch.mockReset();
  resetPrompts();
  await offline.removeAllOfflineData();
  await SecureStore.deleteItemAsync(BINDING_KEY);
});
afterEach(async () => {
  setAuthClient(originalClient);
  await offline.removeAllOfflineData();
  await SecureStore.deleteItemAsync(BINDING_KEY);
});

describe.each([
  ['A: /v1/session 401', '401'],
  ['B: /v1/session 403 SESSION_REVOKED', 'revoked'],
] as const)('%s while /v1/trips keeps answering 200', (_name, mode) => {
  it('the online list goes, no private request is sent, the copy locks with copy and key kept', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    render(<TripListScreen />);
    await settle();
    expect(screen.getByText(SECRET)).toBeTruthy(); // D: loaded online data is on screen before the rejection
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');

    w.net.session = mode;
    w.privateCalls.length = 0;
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    await settle();

    expect(getAccessContext().state).toBe('rejected');
    expect(screen.queryByText(SECRET)).toBeNull(); // cached online data invalidated
    expect(w.privateCalls).toEqual([]); // the reload after the rejection never reached the server
    // a direct request is refused before sending, and a 200 can therefore not bring the session back
    await expect(api.get('/v1/trips')).rejects.toBeInstanceOf(SessionLockedError);
    expect(w.privateCalls).toEqual([]);
    expect(getAccessContext().state).toBe('rejected');
    // the existing reauthentication flow is offered
    expect(screen.getAllByRole('button', { name: 'Sign in' }).length).toBeGreaterThan(0);
    // offline copy: locked, copy and key preserved
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect((await mem.listAll()).some((r) => r.trip_id === TRIP)).toBe(true);
    expect(await keyStored(TRIP)).toBe(true);
  });
});

describe('C: a private request in flight across the rejection', () => {
  it('a 200 that arrives after the rejection is discarded, not returned or shown', async () => {
    const w = await world();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
      if (pathOf(url) === '/v1/trips') await gate;
      return base(url, init);
    });
    const pending = api.get('/v1/trips');
    const settled = pending.then(
      (v) => ({ ok: true as const, v }),
      (e: unknown) => ({ ok: false as const, e }),
    );
    w.net.session = '401';
    expect(await session.verify()).toBe('rejected');
    release();
    const r = await settled;
    expect(r.ok).toBe(false);
    if (!r.ok) expect(r.e).toBeInstanceOf(SessionLockedError);
    expect(getAccessContext().state).toBe('rejected'); // the late 200 did not restore anything
  });

  it('on screen: the list request started before the rejection does not repopulate the list', async () => {
    const w = await world();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
      if (pathOf(url) === '/v1/trips') await gate;
      return base(url, init);
    });
    render(<TripListScreen />);
    await settle();
    w.net.session = 'revoked';
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    release();
    await settle();
    expect(screen.queryByText(SECRET)).toBeNull();
  });
});

describe('direct routes and other private screens after the rejection', () => {
  it.each([
    ['TripOverviewScreen', () => <TripOverviewScreen tripId={TRIP} />],
    ['DraftScreen', () => <DraftScreen tripId={TRIP} versionId={VERSION} />],
    ['HistoryScreen', () => <HistoryScreen tripId={TRIP} />],
    ['TravelersScreen', () => <TravelersScreen tripId={TRIP} />],
    ['ConsentScreen', () => <ConsentScreen tripId={TRIP} />],
    ['SourceScreen', () => <SourceScreen tripId={TRIP} />],
  ])('%s sends no private request and shows no private data', async (_name, el) => {
    const w = await world();
    w.net.session = '401';
    expect(await session.verify()).toBe('rejected');
    w.privateCalls.length = 0;
    render(el());
    await settle();
    expect(w.privateCalls).toEqual([]);
    expect(screen.queryByText(SECRET)).toBeNull();
  });
});

describe('E: explicit reauthentication restores legitimate access', () => {
  it('after a rejection, signIn() verifies through /v1/session and the list loads again', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    render(<TripListScreen />);
    await settle();
    w.net.session = '401';
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    await settle();
    expect(screen.queryByText(SECRET)).toBeNull();
    // a background check that the server answers 200 again does NOT lift the rejection
    w.net.session = 'ok';
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    await settle();
    expect(screen.queryByText(SECRET)).toBeNull();
    // only the explicit sign-in does
    await act(async () => {
      expect(await session.signIn()).toBe('verified');
    });
    await settle();
    expect(getAccessContext().state).toBe('verified');
    expect(screen.getByText(SECRET)).toBeTruthy();
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });
});

describe('F: an ordinary 403 FORBIDDEN is a permission answer, not a rejection', () => {
  it('keeps the session verified and later requests allowed', async () => {
    const w = await world();
    w.net.trips = 'forbidden';
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 403, code: 'FORBIDDEN' });
    expect(getAccessContext().state).toBe('verified');
    w.net.trips = 'ok';
    await expect(api.get('/v1/trips')).resolves.toEqual([tripBody]);
  });

  it('a permission 403 on /v1/session itself does not reject either', async () => {
    const w = await world();
    mockFetch.mockImplementationOnce(async () => reply({ detail: { code: 'FORBIDDEN', message: 'x' } }, 403));
    expect(await session.verify()).toBe('error');
    expect(getAccessContext().state).toBe('verified');
    await expect(api.get('/v1/trips')).resolves.toEqual([tripBody]);
    expect(w.privateCalls).toEqual(['/v1/trips']);
  });
});

describe('G: network failure keeps legitimate offline access', () => {
  it('session check and private requests unreachable: copy stays readable, requests are not blocked as locked', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    w.net.session = 'offline';
    w.net.trips = 'offline';
    expect(await session.verify()).toBe('unreachable');
    expect(getAccessContext().state).toBe('verified');
    await expect(api.get('/v1/trips')).rejects.toBeInstanceOf(OfflineError);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('expired credential while offline (offline_trusted): copy readable, requests still sent', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    session.markExpired();
    expect(getAccessContext().state).toBe('offline_trusted');
    w.net.trips = 'offline';
    await expect(api.get('/v1/trips')).rejects.toBeInstanceOf(OfflineError);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('a 5xx is not a rejection', async () => {
    await world();
    mockFetch.mockImplementationOnce(async () => reply({ detail: { code: 'INTERNAL', message: 'x' } }, 503));
    expect(await session.verify()).toBe('error');
    expect(getAccessContext().state).toBe('verified');
    await expect(api.get('/v1/trips')).resolves.toEqual([tripBody]);
  });

  it('a /v1/session timeout is not a rejection', async () => {
    const kv = memKv();
    const dev = new DevAuthClient(A, kv);
    const s = createSession({ apiBaseUrl: testBinding().api_base_url, store: kv, authClient: () => dev, fetchIdentity: () => new Promise(() => {}), now: () => new Date(), timeoutMs: 20 });
    s.forceForTests('verified', testBinding());
    expect(await s.verify()).toBe('unreachable');
    expect(s.getAccessContext().state).toBe('verified');
  });
});

describe('review H-1: a rejection while no identity is established (`none`) locks too', () => {
  it('first launch: /v1/session 401 while /v1/trips answers 200 -> rejected, nothing private sent or shown', async () => {
    const kv = memKv();
    setAuthClient(new DevAuthClient(A, kv));
    const w = { privateCalls: [] as string[], session: '401' as '401' | 'ok' };
    mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
      const p = pathOf(url);
      if (p === '/v1/session') {
        if (w.session === '401') return reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401);
        return reply({ owner_id: init.headers['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' });
      }
      w.privateCalls.push(p);
      return reply([tripBody]);
    });
    session.forceForTests('none', null);
    render(<TripListScreen />);
    await settle();
    expect(w.privateCalls).toEqual([]); // `none`: no private request before an identity is established
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    await settle();
    expect(getAccessContext()).toMatchObject({ state: 'rejected', binding: null });
    expect(w.privateCalls).toEqual([]);
    expect(screen.queryByText(SECRET)).toBeNull();
    // a background 200 does not establish it; the explicit sign-in does
    w.session = 'ok';
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    expect(w.privateCalls).toEqual([]);
    await act(async () => {
      expect(await session.signIn()).toBe('verified');
    });
    await settle();
    expect(screen.getByText(SECRET)).toBeTruthy();
  });

  it('sign-in from signed_out answered 403 SESSION_REVOKED: rejected, and no private request in the sign-in window', async () => {
    const w = await world();
    await act(async () => {
      await session.signOut();
    });
    expect(getAccessContext().state).toBe('signed_out');
    render(<TripListScreen />);
    await settle();
    w.net.session = 'revoked';
    w.privateCalls.length = 0;
    await act(async () => {
      expect(await session.signIn()).toBe('rejected');
    });
    await settle();
    expect(getAccessContext().state).toBe('rejected');
    expect(w.privateCalls).toEqual([]);
    expect(screen.queryByText(SECRET)).toBeNull();
    await expect(api.get('/v1/trips')).rejects.toBeInstanceOf(SessionLockedError);
  });
});

describe('signed out: the same gate', () => {
  it('no private request is sent and the list shows nothing', async () => {
    const w = await world();
    render(<TripListScreen />);
    await settle();
    expect(screen.getByText(SECRET)).toBeTruthy();
    w.privateCalls.length = 0;
    await act(async () => {
      await session.signOut();
    });
    await settle();
    expect(screen.queryByText(SECRET)).toBeNull();
    await expect(api.post('/v1/trips/import-pilot-fixture')).rejects.toBeInstanceOf(SessionLockedError);
    expect(w.privateCalls).toEqual([]);
  });
});

describe('races around the lock', () => {
  it('rejection while the response body is being read: the body is discarded', async () => {
    const w = await world();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
      if (pathOf(url) !== '/v1/trips') return base(url, init);
      return { ...reply([tripBody]), json: async () => (await gate, [tripBody]) };
    });
    const settled = api.get('/v1/trips').then(
      () => 'resolved',
      (e: unknown) => (e instanceof SessionLockedError ? 'locked' : String(e)),
    );
    await act(async () => {});
    w.net.session = '401';
    expect(await session.verify()).toBe('rejected');
    release();
    expect(await settled).toBe('locked');
  });

  it('a write the server already answered is reported, not hidden; new writes are refused', async () => {
    const w = await world();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: { method: string; headers: Record<string, string> }) => {
      if (init.method === 'DELETE') return (await gate, { ...reply(null, 204) });
      return base(url, init);
    });
    const pending = api.del('/v1/me');
    await act(async () => {});
    w.net.session = '401';
    expect(await session.verify()).toBe('rejected');
    release();
    await expect(pending).resolves.toBeUndefined();
    expect(getAccessContext().state).toBe('rejected'); // its 2xx restored nothing
    await expect(api.del('/v1/me')).rejects.toBeInstanceOf(SessionLockedError);
  });

  it('a list request from before the rejection that answers after a re-sign-in as ANOTHER user is not shown', async () => {
    const w = await world();
    const B = 'owner-b';
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    let held = false;
    mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
      if (pathOf(url) === '/v1/trips' && init.headers['X-Dev-User'] === A && !held) {
        held = true;
        await gate;
        return reply([tripBody]);
      }
      if (pathOf(url) === '/v1/trips') return reply([{ ...tripBody, id: 'b-trip', title: 'Owner B trip' }]);
      return base(url, init);
    });
    render(<TripListScreen />);
    await settle();
    w.net.session = '401';
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    w.net.session = 'ok';
    w.dev.selectUser(B);
    await act(async () => {
      expect(await session.signIn()).toBe('verified');
    });
    await settle();
    expect(getAccessContext().binding?.owner_id).toBe(B);
    release();
    await settle();
    expect(screen.queryByText(SECRET)).toBeNull();
    expect(screen.getByText('Owner B trip')).toBeTruthy();
  });
});

describe('re-review follow-ups', () => {
  it('no identity yet and the server was unreachable: "Retry loading trips" asks /v1/session again and recovers', async () => {
    const kv = memKv();
    setAuthClient(new DevAuthClient(A, kv));
    const net = { up: false, sessionCalls: 0 };
    mockFetch.mockImplementation(async (url: string, init: { headers: Record<string, string> }) => {
      if (!net.up) throw new TypeError('Network request failed');
      if (pathOf(url) === '/v1/session') {
        net.sessionCalls += 1;
        return reply({ owner_id: init.headers['X-Dev-User'], server_instance_id: INSTANCE, auth_mode: 'dev' });
      }
      return reply([tripBody]);
    });
    session.forceForTests('none', null);
    expect(await session.verify()).toBe('unreachable');
    const view = render(<TripListScreen />);
    await settle();
    expect(screen.getByText(/Your sign-in is not confirmed/)).toBeTruthy();
    net.up = true;
    await act(async () => {
      fireEvent.press(screen.getByRole('button', { name: 'Retry loading trips' }));
    });
    await settle();
    expect(net.sessionCalls).toBe(1);
    expect(getAccessContext().state).toBe('verified');
    // the root layout remounts its screens on the new generation; a fresh mount loads the list
    view.unmount();
    render(<TripListScreen />);
    await settle();
    expect(screen.getByText(SECRET)).toBeTruthy();
  });

  it('"Delete all my data" while the session is rejected mid-delete: the confirmed erasure removes the copy and key, and says so', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    const w = await world();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: { method: string; headers: Record<string, string> }) => {
      if (init.method === 'DELETE' && pathOf(url) === '/v1/me') return (await gate, reply(null, 204));
      return base(url, init);
    });
    const alerts: [string, string | undefined][] = [];
    jest.spyOn(Alert, 'alert').mockImplementation((title, message, buttons) => {
      alerts.push([title, message]);
      buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });
    render(<TripListScreen />);
    await settle();
    fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
    await settle();
    w.net.session = '401';
    await act(async () => {
      expect(await session.verify()).toBe('rejected');
    });
    release();
    await settle();
    expect(alerts.map(([t]) => t)).toContain('Data deleted from the server');
    // Privacy review M3 (WP-PROVIDERS-INTEGRATION): the erasure was confirmed (2xx), so the copy snapshotted before
    // the request is removed by stored identity although the session is rejected now (was: kept, "stay locked").
    expect(alerts.find(([t]) => t === 'Data deleted from the server')?.[1]).toMatch(/were removed from this device/);
    expect((await mem.listAll()).some((r) => r.trip_id === TRIP)).toBe(false);
    expect(await keyStored(TRIP)).toBe(false);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('none');
    expect(getAccessContext().state).toBe('rejected'); // the removal did not unlock or change the session
    jest.restoreAllMocks();
  });

  it('"Delete all my data" while the user switches to ANOTHER account mid-delete: the other account’s copy and key survive', async () => {
    const B = 'owner-b';
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // A's copy
    await downloadAs(mem, fakeIo('a', OTHER, { server: { apiBaseUrl: testBinding().api_base_url, ownerId: B, serverInstanceId: INSTANCE } }), OTHER);
    const w = await world();
    let release!: () => void;
    const gate = new Promise<void>((r) => (release = r));
    const base = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: { method: string; headers: Record<string, string> }) => {
      if (init.method === 'DELETE' && pathOf(url) === '/v1/me') return (await gate, reply(null, 204));
      return base(url, init);
    });
    const alerts: string[] = [];
    jest.spyOn(Alert, 'alert').mockImplementation((title, _message, buttons) => {
      alerts.push(title);
      buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });
    render(<TripListScreen />);
    await settle();
    fireEvent.press(screen.getByRole('button', { name: 'Delete all my data' }));
    await settle();
    w.dev.selectUser(B);
    await act(async () => {
      expect(await session.signIn()).toBe('verified');
    });
    expect(getAccessContext().binding?.owner_id).toBe(B);
    release();
    await settle();
    expect(alerts).toContain('Data deleted from the server');
    const copies = await listCopies(mem);
    expect(copies.find((c) => c.tripId === OTHER)?.kind).toBe('readable'); // B's copy untouched
    expect(await keyStored(OTHER)).toBe(true);
    // Privacy review M3: A's erased copy and key are removed by stored identity (was: kept, locked)
    expect(copies.find((c) => c.tripId === TRIP)).toBeUndefined();
    expect(await keyStored(TRIP)).toBe(false);
    jest.restoreAllMocks();
  });
});
