// Adversarial QA for the trip-list refresh (WP-02): failed imports, failed refetches, overlapping focus/pull reloads,
// unmount during a request, delete-all-my-data, and that offline copies are reconciled only against a fresh,
// successful server list (and even then never removed for being absent from it: WP-OFFLINE). Uses the real expo-router Stack so focus events come from navigation.
// Synthetic data only: no real places, dates of travel, bookings or locations.
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react-native';
import { router, Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import { Alert, RefreshControl, Text } from 'react-native';

import { ApiError, OfflineError } from '../api/client';
import type { Trip } from '../api/types';
import { describeError, useLoad } from '../hooks/useLoad';
import * as offline from '../offline';
import { downloadPackage, listCopies } from '../offline/package';
import { getPrompts } from '../offline/prompts';
import { HistoryScreen } from '../screens/HistoryScreen';
import { SourceScreen } from '../screens/SourceScreen';
import { TripListScreen } from '../screens/TripListScreen';
import { NOW, fakeIo } from '../test-utils/offline';

jest.unmock('expo-router');

const synthetic = (id: string, title: string): Trip => ({
  id,
  title,
  start_date: '2000-01-01',
  end_date: '2000-01-02',
  published_version_id: null,
  imported_version_id: null,
  open_draft_ids: [],
});
const TRIP_A = synthetic('00000000-0000-4000-8000-0000000000a1', 'QA synthetic trip A');
const TRIP_B = synthetic('00000000-0000-4000-8000-0000000000b2', 'QA synthetic trip B');
const TRIP_X = synthetic('00000000-0000-4000-8000-0000000000c3', 'QA synthetic imported trip');
const GONE_ID = '00000000-0000-4000-8000-0000000000d4'; // a trip that no longer exists on the server
const IMPORT_LABEL = 'Import pilot itinerary (Oct 21–27, 2026)';
const DELETE_LABEL = 'Delete all my data';
const OFFLINE_TEXT = /Cannot reach the trip server/;

// --- fake server -------------------------------------------------------------------------------------------------
type Mode = 'ok' | 'offline' | 'error' | 'hold';
type Held = { resolve: (trips: Trip[]) => void; failOffline: () => void };

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const serverError = () => reply({ detail: { code: 'SYNTHETIC_FAILURE', message: 'Synthetic server failure' } }, 500);
const networkDown = () => new TypeError('Network request failed');

let serverTrips: Trip[] = [];
let listMode: Mode = 'ok';
let importMode: Mode = 'ok';
let deleteMode: Mode = 'ok';
let held: Held[] = [];

beforeEach(() => {
  serverTrips = [];
  listMode = 'ok';
  importMode = 'ok';
  deleteMode = 'ok';
  held = [];
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
    const { pathname } = new URL(String(url));
    const method = init?.method ?? 'GET';
    if (method === 'GET' && pathname === '/v1/trips') {
      if (listMode === 'offline') throw networkDown();
      if (listMode === 'error') return serverError();
      if (listMode === 'hold') {
        return new Promise((res, rej) => {
          held.push({ resolve: (trips) => res(reply([...trips])), failOffline: () => rej(networkDown()) });
        });
      }
      return reply([...serverTrips]);
    }
    const status = /^\/v1\/trips\/([^/]+)\/status$/.exec(pathname);
    if (method === 'GET' && status) {
      // No tombstones on this fake server: a trip it does not have is a plain 404, which is not a deletion.
      const t = serverTrips.find((x) => x.id === decodeURIComponent(status[1]));
      return t
        ? reply({ trip_id: t.id, state: 'active', deleted_at: null, server_instance_id: 'synthetic-instance-1' })
        : reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404);
    }
    if (method === 'POST' && pathname === '/v1/trips/import-pilot-fixture') {
      if (importMode === 'offline') throw networkDown();
      if (importMode === 'error') return serverError();
      serverTrips = [...serverTrips, TRIP_X];
      return reply(TRIP_X);
    }
    if (method === 'DELETE' && pathname === '/v1/me') {
      if (deleteMode === 'offline') throw networkDown();
      if (deleteMode === 'error') return serverError();
      serverTrips = [];
      return reply(null, 204);
    }
    return new Promise(() => {}); // anything else stays pending; this suite only inspects the list
  });
});

const isListGet = ([url, init]: [string, { method?: string } | undefined]) =>
  new URL(String(url)).pathname === '/v1/trips' && (init?.method ?? 'GET') === 'GET';
const listGets = () => mockFetch.mock.calls.filter(isListGet).length;
const callsTo = (method: string, path: string) =>
  mockFetch.mock.calls.filter(([url, init]) => new URL(String(url)).pathname === path && (init?.method ?? 'GET') === method)
    .length;

const settle = () => act(async () => {});
const control = () => screen.UNSAFE_getByType(RefreshControl);
const spinnerShown = () => screen.queryByLabelText('Loading') !== null;
const isDisabled = (label: string) => screen.getByRole('button', { name: label }).props.accessibilityState?.disabled === true;

function Layout() {
  return <Stack />;
}

async function openList() {
  const rendered = renderRouter(
    {
      _layout: Layout,
      index: TripListScreen,
      'trip/[tripId]/index': () => <Text>Trip stub</Text>,
      other: () => <Text>Other stub</Text>,
    },
    { initialUrl: '/' },
  );
  await settle();
  return rendered;
}

async function leaveAndReturn() {
  await act(async () => router.push('/other'));
  await settle();
  await act(async () => router.back());
  await settle();
}

let reconcile: jest.SpyInstance;
beforeEach(() => {
  reconcile = jest.spyOn(offline, 'reconcileOfflineCopies');
});
afterEach(() => {
  reconcile.mockRestore();
  jest.restoreAllMocks();
});
const reconciledWith = () => reconcile.mock.calls.map(([ids]) => [...(ids as string[])].sort());

// --- import failures ---------------------------------------------------------------------------------------------
describe('import failures', () => {
  it.each([
    ['server error (ApiError)', 'error' as Mode, /Synthetic server failure/],
    ['no connection (OfflineError)', 'offline' as Mode, OFFLINE_TEXT],
  ])('%s: shows the error, stays on the list, no reload, list unchanged', async (_name, mode, message) => {
    serverTrips = [TRIP_A];
    const app = await openList();
    expect(listGets()).toBe(1);
    importMode = mode;

    fireEvent.press(screen.getByRole('button', { name: IMPORT_LABEL }));
    await settle();
    await settle();

    expect(screen.getByText(message)).toBeTruthy();
    expect(app.getPathname()).toBe('/');
    expect(listGets()).toBe(1); // no refetch after a failed import
    expect(callsTo('POST', '/v1/trips/import-pilot-fixture')).toBe(1); // no retry storm
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(screen.queryByText(TRIP_X.title)).toBeNull();
    expect(isDisabled(IMPORT_LABEL)).toBe(false); // busy cleared, user may retry deliberately
    expect(reconcile).toHaveBeenCalledTimes(1); // only the initial fresh list
  });

  it('a later successful import clears the earlier import error', async () => {
    await openList();
    importMode = 'offline';
    fireEvent.press(screen.getByRole('button', { name: IMPORT_LABEL }));
    await settle();
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();

    importMode = 'ok';
    fireEvent.press(screen.getByRole('button', { name: IMPORT_LABEL }));
    await settle();
    await act(async () => router.back());
    await settle();
    expect(screen.queryByText(OFFLINE_TEXT)).toBeNull();
    expect(screen.getByText(TRIP_X.title)).toBeTruthy();
  });
});

// --- overlapping reloads -----------------------------------------------------------------------------------------
describe('overlapping focus and pull-to-refresh reloads', () => {
  it('pull during an in-flight focus refetch: the newest response wins, the older empty one is ignored', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'hold';
    await leaveAndReturn(); // focus refetch F is now in flight
    expect(held).toHaveLength(1);
    expect(spinnerShown()).toBe(true);

    let pull!: Promise<void>;
    act(() => {
      pull = control().props.onRefresh();
    });
    expect(held).toHaveLength(2);
    expect(control().props.refreshing).toBe(true);
    expect(spinnerShown()).toBe(false); // the pull indicator replaces the inline spinner

    await act(async () => {
      held[1].resolve([TRIP_A, TRIP_B]);
      await pull;
    });
    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
    expect(control().props.refreshing).toBe(false);

    await act(async () => held[0].resolve([])); // the older focus response arrives last, and says "nothing"
    await settle();
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
    expect(screen.queryByText('No trips yet.')).toBeNull();
    expect(spinnerShown()).toBe(false);
    expect(control().props.refreshing).toBe(false);
    // The stale empty list must never reach reconciliation (it would put every offline copy in question).
    expect(reconciledWith()).not.toContainEqual([]);
    expect(reconciledWith().at(-1)).toEqual([TRIP_A.id, TRIP_B.id].sort());
  });

  it('many rapid focus changes and pulls: one final state from the last request, indicators idle', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'hold';
    const pulls: Promise<void>[] = [];
    for (let i = 0; i < 4; i++) {
      await leaveAndReturn();
      act(() => {
        pulls.push(control().props.onRefresh());
      });
    }
    expect(held).toHaveLength(8);
    // Resolve the newest first, then every older one with conflicting content, newest-to-oldest.
    await act(async () => held[7].resolve([TRIP_B]));
    for (let i = 6; i >= 0; i--) {
      await act(async () => (i % 2 ? held[i].failOffline() : held[i].resolve([TRIP_A, TRIP_X])));
    }
    await act(async () => {
      await Promise.all(pulls);
    });
    await settle();

    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
    expect(screen.queryByText(TRIP_A.title)).toBeNull();
    expect(screen.queryByText(TRIP_X.title)).toBeNull();
    expect(screen.queryByText(OFFLINE_TEXT)).toBeNull(); // older offline failures did not mark the newer success
    expect(isDisabled(IMPORT_LABEL)).toBe(false);
    expect(spinnerShown()).toBe(false);
    expect(control().props.refreshing).toBe(false);
    expect(reconciledWith()).toEqual([[TRIP_A.id], [TRIP_B.id]]); // initial + the single final fresh list
  });

  it('a refetch started while the previous one is still loading does not leave the spinner on', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'hold';
    await leaveAndReturn();
    await leaveAndReturn();
    expect(held).toHaveLength(2);
    await act(async () => held[0].resolve([TRIP_A]));
    expect(spinnerShown()).toBe(true); // the newer request is still running
    await act(async () => held[1].resolve([TRIP_A]));
    expect(spinnerShown()).toBe(false);
  });
});

// --- offline / recovery ------------------------------------------------------------------------------------------
describe('offline list and recovery', () => {
  it('pull-to-refresh while offline keeps the error; once the server returns the list recovers', async () => {
    listMode = 'offline';
    await openList();
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();
    expect(isDisabled(IMPORT_LABEL)).toBe(true);
    expect(isDisabled(DELETE_LABEL)).toBe(true);
    expect(reconcile).not.toHaveBeenCalled();

    await act(async () => {
      await control().props.onRefresh();
    });
    expect(listGets()).toBe(2);
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();
    expect(control().props.refreshing).toBe(false);
    expect(reconcile).not.toHaveBeenCalled();

    listMode = 'ok';
    serverTrips = [TRIP_A];
    await act(async () => {
      await control().props.onRefresh();
    });
    await settle();
    expect(listGets()).toBe(3);
    expect(screen.queryByText(OFFLINE_TEXT)).toBeNull();
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(isDisabled(IMPORT_LABEL)).toBe(false);
    expect(isDisabled(DELETE_LABEL)).toBe(false);
    expect(control().props.refreshing).toBe(false);
    expect(reconciledWith()).toEqual([[TRIP_A.id]]);
  });

  it('a server error (not offline) on refetch keeps the list, keeps import enabled, and does not reconcile', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'error';
    serverTrips = [];
    await leaveAndReturn();
    expect(screen.getByText(/Synthetic server failure/)).toBeTruthy();
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(isDisabled(IMPORT_LABEL)).toBe(false);
    expect(reconcile).toHaveBeenCalledTimes(1);
  });
});

// --- offline copies are only reconciled against a fresh, successful list ---------------------------------------
describe('offline copies vs. stale lists', () => {
  // The packaged synthetic copies end on a fixed date, so the clock is pinned or the 30-day retention rule would
  // expire them. renderRouter() calls jest.useFakeTimers() itself (resetting the clock to the real date), so the
  // time is set after it renders.
  const openListPinned = async () => {
    const app = await openList();
    jest.setSystemTime(NOW);
    return app;
  };
  afterEach(async () => {
    await act(async () => offline.removeAllOfflineData()); // also clears questions shown by the still-mounted list
    jest.useRealTimers();
  });

  const copyIds = async () => (await listCopies(offline.offlineStore)).map((c) => c.tripId).sort();
  const seedCopy = (tripId: string) => act(async () => void (await downloadPackage(offline.offlineStore, fakeIo('a', tripId), tripId)));

  it('import succeeds but the list refetch fails offline: copies survive; a fresh list only asks about the missing one', async () => {
    serverTrips = [TRIP_A];
    await openListPinned();
    await seedCopy(TRIP_X.id); // a copy of the trip about to exist on the server
    await seedCopy(GONE_ID); // positive control: a copy of a trip that does not exist on the server
    expect(await copyIds()).toEqual([TRIP_X.id, GONE_ID].sort());

    listMode = 'offline';
    fireEvent.press(screen.getByRole('button', { name: IMPORT_LABEL }));
    await settle();
    await settle();
    expect(listGets()).toBe(2);
    expect(reconcile).toHaveBeenCalledTimes(1); // only the mount, before the copies existed
    expect(await copyIds()).toEqual([TRIP_X.id, GONE_ID].sort()); // nothing deleted against the stale [A]

    await act(async () => router.back()); // focus refetch, still offline
    await settle();
    expect(listGets()).toBe(3);
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();
    expect(reconcile).toHaveBeenCalledTimes(1);
    expect(await copyIds()).toEqual([TRIP_X.id, GONE_ID].sort());

    listMode = 'ok';
    await act(async () => {
      await control().props.onRefresh();
    });
    await settle();
    await settle();
    expect(reconciledWith().at(-1)).toEqual([TRIP_A.id, TRIP_X.id].sort());
    // WP-OFFLINE: absence from the list (and the 404 status that follows) is not a deletion. Both copies are kept;
    // only the unlisted one was checked, and the user is asked about it.
    expect(await copyIds()).toEqual([TRIP_X.id, GONE_ID].sort());
    expect(callsTo('GET', `/v1/trips/${GONE_ID}/status`)).toBe(1);
    expect(callsTo('GET', `/v1/trips/${TRIP_X.id}/status`)).toBe(0);
    expect(getPrompts().asks.map((a) => [a.tripId, a.reason])).toEqual([[GONE_ID, 'not_found']]);
    expect(screen.getByRole('button', { name: 'Keep vegas-pilot-2026 on this device' })).toBeTruthy();
  });

  it('a superseded empty response never deletes copies', async () => {
    serverTrips = [TRIP_A];
    await openListPinned();
    await seedCopy(TRIP_A.id);
    listMode = 'hold';
    await leaveAndReturn();
    act(() => void control().props.onRefresh());
    await act(async () => held[1].resolve([TRIP_A]));
    await act(async () => held[0].resolve([])); // older response: "no trips"
    await settle();
    await settle();
    expect(reconciledWith()).not.toContainEqual([]);
    expect(await copyIds()).toEqual([TRIP_A.id]);
  });
});

// --- unmount -----------------------------------------------------------------------------------------------------
describe('unmount during a request', () => {
  it('responses and pull completion after unmount write no state and log nothing', async () => {
    serverTrips = [TRIP_A];
    const app = await openList();
    listMode = 'hold';
    await leaveAndReturn();
    let pull!: Promise<void>;
    act(() => {
      pull = control().props.onRefresh();
    });
    const errors = jest.spyOn(console, 'error');
    const warns = jest.spyOn(console, 'warn');
    const callsBefore = reconcile.mock.calls.length;
    app.unmount();

    await act(async () => {
      held[1].resolve([]);
      held[0].failOffline();
      await pull;
    });
    await settle();
    expect(errors).not.toHaveBeenCalled();
    expect(warns).not.toHaveBeenCalled();
    expect(reconcile.mock.calls.length).toBe(callsBefore);
  });

  it('useLoad: a reload issued and resolved after unmount does not update state', async () => {
    let resolveLate!: (v: string) => void;
    let n = 0;
    const loader = jest.fn(() => (++n === 1 ? Promise.resolve('first') : new Promise<string>((r) => (resolveLate = r))));
    const { result, unmount } = renderHook(() => useLoad(loader, []));
    await settle();
    const reload = result.current.reload;
    const snapshot = { ...result.current };
    const errors = jest.spyOn(console, 'error');
    unmount();
    let p!: Promise<void>;
    act(() => {
      p = reload();
    });
    await act(async () => {
      resolveLate('late');
      await p;
    });
    expect(result.current.data).toBe(snapshot.data);
    expect(errors).not.toHaveBeenCalled();
  });
});

// --- delete all my data ------------------------------------------------------------------------------------------
describe('delete all my data', () => {
  const confirmDestructive = () =>
    jest.spyOn(Alert, 'alert').mockImplementation((_t, _m, buttons) => {
      void buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });

  it('after a successful server delete the list reloads and shows no trips', async () => {
    serverTrips = [TRIP_A, TRIP_B];
    await openList();
    confirmDestructive();
    fireEvent.press(screen.getByRole('button', { name: DELETE_LABEL }));
    await settle();
    await settle();
    expect(callsTo('DELETE', '/v1/me')).toBe(1);
    expect(listGets()).toBe(2);
    expect(screen.getByText('No trips yet.')).toBeTruthy();
    expect(screen.queryByText(TRIP_A.title)).toBeNull();
    expect(isDisabled(DELETE_LABEL)).toBe(false);
  });

  it.each([
    ['offline', 'offline' as Mode, OFFLINE_TEXT],
    ['server error', 'error' as Mode, /Synthetic server failure/],
  ])('server delete fails (%s): error shown, no reload, list kept', async (_n, mode, message) => {
    serverTrips = [TRIP_A];
    await openList();
    deleteMode = mode;
    confirmDestructive();
    fireEvent.press(screen.getByRole('button', { name: DELETE_LABEL }));
    await settle();
    expect(screen.getByText(message)).toBeTruthy();
    expect(listGets()).toBe(1);
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(isDisabled(DELETE_LABEL)).toBe(false);
  });
});

// --- other useLoad callers ---------------------------------------------------------------------------------------
describe('other useLoad callers', () => {
  it.each([
    ['HistoryScreen', (id: string) => <HistoryScreen tripId={id} />, (id: string) => `/v1/trips/${id}/versions`],
    ['SourceScreen', (id: string) => <SourceScreen tripId={id} />, (id: string) => `/v1/trips/${id}/raw-imports`],
  ])('%s fetches exactly once on mount and once per tripId change', async (_name, el, path) => {
    const count = (id: string) => callsTo('GET', path(id));
    const view = render(el(TRIP_A.id));
    await settle();
    expect(count(TRIP_A.id)).toBe(1);
    view.rerender(el(TRIP_A.id));
    await settle();
    expect(count(TRIP_A.id)).toBe(1);
    view.rerender(el(TRIP_B.id));
    await settle();
    expect(count(TRIP_A.id)).toBe(1);
    expect(count(TRIP_B.id)).toBe(1);
    view.unmount();
  });

  it('useLoad: when deps change, a late response for the old deps does not replace the new data', async () => {
    const pending = new Map<string, (v: string) => void>();
    const { result, rerender } = renderHook(
      ({ id }: { id: string }) => useLoad(() => new Promise<string>((r) => pending.set(id, r)), [id]),
      { initialProps: { id: 'one' } },
    );
    rerender({ id: 'two' });
    await act(async () => pending.get('two')!('data-two'));
    await act(async () => pending.get('one')!('data-one'));
    expect(result.current.data).toBe('data-two');
    expect(result.current.loading).toBe(false);
  });
});

// --- property: arbitrary interleavings ---------------------------------------------------------------------------
describe('useLoad property: only the latest request writes state', () => {
  // Deterministic PRNG so failures are reproducible from the printed seed.
  function mulberry32(seed: number) {
    return () => {
      seed |= 0;
      seed = (seed + 0x6d2b79f5) | 0;
      let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  type Outcome = { kind: 'ok'; value: number } | { kind: 'offline' } | { kind: 'api' };
  type Req = { id: number; resolve: (v: number) => void; reject: (e: unknown) => void; done: boolean };

  it('matches a reference model over 150 random schedules', async () => {
    for (let seed = 1; seed <= 150; seed++) {
      const rnd = mulberry32(seed);
      const reqs: Req[] = [];
      const loader = () =>
        new Promise<number>((resolve, reject) => {
          reqs.push({ id: reqs.length, resolve, reject, done: false });
        });
      const { result, unmount } = renderHook(() => useLoad(loader, []));
      await settle();
      // Reference model.
      let latest = 0;
      const model = { data: null as number | null, error: null as string | null, offline: false };

      const finish = async (r: Req) => {
        const roll = rnd();
        const outcome: Outcome = roll < 0.6 ? { kind: 'ok', value: seed * 1000 + r.id } : roll < 0.8 ? { kind: 'offline' } : { kind: 'api' };
        r.done = true;
        const err = outcome.kind === 'offline' ? new OfflineError('Network request failed') : new ApiError(500, 'X', 'Synthetic');
        await act(async () => {
          if (outcome.kind === 'ok') r.resolve(outcome.value);
          else r.reject(err);
        });
        if (r.id === latest) {
          if (outcome.kind === 'ok') Object.assign(model, { data: outcome.value, error: null, offline: false });
          else Object.assign(model, { error: describeError(err), offline: outcome.kind === 'offline' });
        }
      };

      const steps = 5 + Math.floor(rnd() * 20);
      for (let i = 0; i < steps; i++) {
        const open = reqs.filter((r) => !r.done);
        if (open.length === 0 || rnd() < 0.45) {
          act(() => void result.current.reload());
          latest = reqs.length - 1;
        } else {
          await finish(open[Math.floor(rnd() * open.length)]);
        }
        const ctx = `seed=${seed} step=${i}`;
        expect({ ctx, data: result.current.data }).toEqual({ ctx, data: model.data });
        expect({ ctx, error: result.current.error, offline: result.current.offline }).toEqual({
          ctx,
          error: model.error,
          offline: model.offline,
        });
        expect({ ctx, loading: result.current.loading }).toEqual({ ctx, loading: !reqs[latest].done });
      }
      // Drain in random order; the final state must be the latest request's outcome and loading must end false.
      let open = reqs.filter((r) => !r.done);
      while (open.length) {
        await finish(open[Math.floor(rnd() * open.length)]);
        open = reqs.filter((r) => !r.done);
      }
      expect({ seed, loading: result.current.loading }).toEqual({ seed, loading: false });
      expect({ seed, data: result.current.data, error: result.current.error }).toEqual({ seed, data: model.data, error: model.error });
      unmount();
    }
  });
});
