// The trip list must reflect server changes without an app restart: after import, when the screen regains focus,
// and on pull-to-refresh. Uses the real expo-router Stack (unmocked below) so focus events come from navigation.
import { act, fireEvent, renderHook, screen } from '@testing-library/react-native';
import { router, Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import { RefreshControl, Text } from 'react-native';

import type { Trip } from '../api/types';
import { OfflineError } from '../api/client';
import { useLoad } from '../hooks/useLoad';
import * as offline from '../offline';
import { TripListScreen } from '../screens/TripListScreen';

jest.unmock('expo-router');

// Synthetic data only: no real places, dates or bookings.
const synthetic = (id: string, title: string): Trip => ({
  id,
  title,
  start_date: '2000-01-01',
  end_date: '2000-01-02',
  published_version_id: null,
  imported_version_id: null,
  open_draft_ids: [],
});
const TRIP_A = synthetic('00000000-0000-4000-8000-00000000000a', 'Synthetic test trip A');
const TRIP_B = synthetic('00000000-0000-4000-8000-00000000000b', 'Synthetic test trip B');
const IMPORT_LABEL = 'Import pilot itinerary (Oct 21–27, 2026)';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body });

let serverTrips: Trip[] = [];
let listOffline = false;
let importedTrip: Trip = TRIP_A;

beforeEach(() => {
  serverTrips = [];
  listOffline = false;
  importedTrip = TRIP_A;
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
    const { pathname } = new URL(String(url));
    const method = init?.method ?? 'GET';
    if (method === 'GET' && pathname === '/v1/trips') {
      if (listOffline) throw new TypeError('Network request failed');
      return reply([...serverTrips]);
    }
    if (method === 'POST' && pathname === '/v1/trips/import-pilot-fixture') {
      serverTrips = [...serverTrips, importedTrip];
      return reply(importedTrip);
    }
    return new Promise(() => {}); // anything else stays pending; this suite only inspects the list
  });
});

const listGets = () =>
  mockFetch.mock.calls.filter(([url, init]) => new URL(String(url)).pathname === '/v1/trips' && (init?.method ?? 'GET') === 'GET')
    .length;

const settle = () => act(async () => {});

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

describe('trip list refresh', () => {
  it('shows an imported trip after navigating back, without a restart', async () => {
    const app = await openList();
    expect(screen.getByText('No trips yet.')).toBeTruthy();

    fireEvent.press(screen.getByRole('button', { name: IMPORT_LABEL }));
    await settle();
    expect(app.getPathname()).toBe(`/trip/${TRIP_A.id}`);
    expect(listGets()).toBe(2); // the import itself refreshed the list, before any focus change

    await act(async () => router.back());
    await settle();
    expect(app.getPathname()).toBe('/');
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(screen.queryByText('No trips yet.')).toBeNull();
  });

  it('refetches when the list regains focus', async () => {
    serverTrips = [TRIP_A];
    await openList();
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(listGets()).toBe(1);

    await act(async () => router.push('/other'));
    await settle();
    serverTrips = [TRIP_A, TRIP_B]; // changed elsewhere while the list was in the background
    await act(async () => router.back());
    await settle();

    expect(listGets()).toBe(2);
    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
  });

  it('pull-to-refresh refetches and the indicator returns to idle', async () => {
    serverTrips = [TRIP_A];
    await openList();
    serverTrips = [TRIP_A, TRIP_B];

    const control = () => screen.UNSAFE_getByType(RefreshControl);
    expect(control().props.refreshing).toBe(false);
    await act(async () => {
      await control().props.onRefresh();
    });
    await settle();

    expect(listGets()).toBe(2);
    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
    expect(control().props.refreshing).toBe(false);
  });

  it('initial mount fetches the list exactly once', async () => {
    serverTrips = [TRIP_A];
    await openList();
    await settle();
    expect(listGets()).toBe(1);
  });

  it('a failed refetch keeps the shown list and does not reconcile offline copies against it', async () => {
    const reconcile = jest.spyOn(offline, 'reconcileOfflineCopies');
    serverTrips = [TRIP_A];
    await openList();
    expect(reconcile).toHaveBeenCalledTimes(1);
    expect(reconcile).toHaveBeenLastCalledWith([TRIP_A.id]);

    await act(async () => router.push('/other'));
    await settle();
    listOffline = true;
    await act(async () => router.back());
    await settle();

    expect(listGets()).toBe(2); // the refetch was attempted and failed
    expect(screen.getByText(/Cannot reach the trip server/)).toBeTruthy();
    expect(screen.getByText(TRIP_A.title)).toBeTruthy(); // previously shown list kept
    expect(reconcile).toHaveBeenCalledTimes(1); // never reconciled against the stale list
    reconcile.mockRestore();
  });
});

describe('useLoad request ordering', () => {
  function deferred<T>() {
    let resolve!: (v: T) => void;
    let reject!: (e: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
      resolve = res;
      reject = rej;
    });
    return { promise, resolve, reject };
  }

  it('an older reload resolving last does not overwrite the newer result', async () => {
    const pending: ReturnType<typeof deferred<string>>[] = [];
    const loader = () => {
      const d = deferred<string>();
      pending.push(d);
      return d.promise;
    };
    const { result } = renderHook(() => useLoad(loader, []));
    await act(async () => pending[0].resolve('initial'));
    expect(result.current.data).toBe('initial');

    let first!: Promise<void>;
    let second!: Promise<void>;
    act(() => {
      first = result.current.reload();
      second = result.current.reload();
    });
    await act(async () => {
      pending[2].resolve('newer');
      await second;
    });
    expect(result.current.data).toBe('newer');
    expect(result.current.loading).toBe(false);

    await act(async () => {
      pending[1].resolve('older');
      await first;
    });
    expect(result.current.data).toBe('newer');
    expect(result.current.loading).toBe(false);
  });

  it('an older reload failing last does not mark a newer success as offline', async () => {
    const pending: ReturnType<typeof deferred<string>>[] = [];
    const loader = () => {
      const d = deferred<string>();
      pending.push(d);
      return d.promise;
    };
    const { result } = renderHook(() => useLoad(loader, []));
    await act(async () => pending[0].resolve('initial'));

    let first!: Promise<void>;
    let second!: Promise<void>;
    act(() => {
      first = result.current.reload();
      second = result.current.reload();
    });
    await act(async () => {
      pending[2].resolve('newer');
      await second;
    });
    await act(async () => {
      pending[1].reject(new OfflineError('Network request failed'));
      await first;
    });
    expect(result.current.data).toBe('newer');
    expect(result.current.error).toBeNull();
    expect(result.current.offline).toBe(false);
    expect(result.current.loading).toBe(false);
  });
});
