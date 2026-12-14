// Review findings for the trip-list refresh (WP-02):
//  1. The pull-to-refresh indicator follows the latest list request, not the pull's own request.
//  2. A failed list load offers an accessible "Retry loading trips" button (pull gestures are hard with a screen reader).
// Uses the real expo-router Stack so focus events come from navigation. Synthetic data only.
import { act, fireEvent, screen } from '@testing-library/react-native';
import { router, Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import { RefreshControl, Text } from 'react-native';

import type { Trip } from '../api/types';
import { TripListScreen } from '../screens/TripListScreen';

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
const TRIP_A = synthetic('00000000-0000-4000-8000-0000000000a1', 'Review synthetic trip A');
const TRIP_B = synthetic('00000000-0000-4000-8000-0000000000b2', 'Review synthetic trip B');
const OFFLINE_TEXT = /Cannot reach the trip server/;
const RETRY_LABEL = 'Retry loading trips';

// --- fake server -------------------------------------------------------------------------------------------------
type Mode = 'ok' | 'offline' | 'hold';
type Held = { resolve: (trips: Trip[]) => void; failOffline: () => void };

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const networkDown = () => new TypeError('Network request failed');

let serverTrips: Trip[] = [];
let listMode: Mode = 'ok';
let held: Held[] = [];

beforeEach(() => {
  serverTrips = [];
  listMode = 'ok';
  held = [];
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
    const { pathname } = new URL(String(url));
    const method = init?.method ?? 'GET';
    if (method === 'GET' && pathname === '/v1/trips') {
      if (listMode === 'offline') throw networkDown();
      if (listMode === 'hold') {
        return new Promise((res, rej) => {
          held.push({ resolve: (trips) => res(reply([...trips])), failOffline: () => rej(networkDown()) });
        });
      }
      return reply([...serverTrips]);
    }
    return new Promise(() => {}); // anything else stays pending; this suite only inspects the list
  });
});

const listGets = () =>
  mockFetch.mock.calls.filter(
    ([url, init]) => new URL(String(url)).pathname === '/v1/trips' && (init?.method ?? 'GET') === 'GET',
  ).length;

const settle = () => act(async () => {});
const control = () => screen.UNSAFE_getByType(RefreshControl);
const spinnerShown = () => screen.queryByLabelText('Loading') !== null;
const retryButton = () => screen.queryByRole('button', { name: RETRY_LABEL });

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

// --- 1. pull indicator follows the latest request ---------------------------------------------------------------
describe('pull-to-refresh indicator follows the latest list request', () => {
  it('a focus refetch that supersedes a pending pull clears the pull indicator when it settles', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'hold';

    act(() => void control().props.onRefresh()); // pull A, left pending
    expect(held).toHaveLength(1);
    expect(control().props.refreshing).toBe(true);

    await leaveAndReturn(); // focus refetch B supersedes A
    expect(held).toHaveLength(2);
    await act(async () => held[1].resolve([TRIP_A, TRIP_B]));
    await settle();

    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
    expect(spinnerShown()).toBe(false);
    expect(control().props.refreshing).toBe(false); // must not wait for the superseded pull A

    await act(async () => held[0].resolve([])); // A finally settles; nothing changes
    await settle();
    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
    expect(control().props.refreshing).toBe(false);
  });

  it('an older pull settling late does not clear the indicator while a newer pull is still in flight', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'hold';

    act(() => void control().props.onRefresh()); // pull A
    act(() => void control().props.onRefresh()); // pull B supersedes A
    expect(held).toHaveLength(2);

    await act(async () => held[0].resolve([TRIP_A]));
    await settle();
    expect(control().props.refreshing).toBe(true); // B is still running

    await act(async () => held[1].resolve([TRIP_A, TRIP_B]));
    await settle();
    expect(control().props.refreshing).toBe(false);
    expect(screen.getByText(TRIP_B.title)).toBeTruthy();
  });

  it('a pull never renders with the indicator off while its request is loading', async () => {
    serverTrips = [TRIP_A];
    await openList();
    listMode = 'hold';
    act(() => void control().props.onRefresh());
    expect(control().props.refreshing).toBe(true);
    expect(spinnerShown()).toBe(false); // the pull indicator replaces the inline spinner
    await settle();
    expect(control().props.refreshing).toBe(true);
    await act(async () => held[0].resolve([TRIP_A]));
    await settle();
    expect(control().props.refreshing).toBe(false);
  });
});

// --- 2. accessible retry -----------------------------------------------------------------------------------------
describe('accessible retry when the trip list fails to load', () => {
  it('is absent when the list loads successfully', async () => {
    serverTrips = [TRIP_A];
    await openList();
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(retryButton()).toBeNull();
  });

  it('appears after an offline failure; pressing it refetches and, once the server is back, shows the trip', async () => {
    listMode = 'offline';
    await openList();
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();
    const retry = retryButton();
    expect(retry).not.toBeNull();
    expect(retry!.props.accessibilityState?.disabled).toBe(false);
    expect(listGets()).toBe(1);

    // Still offline: the retry refetches, the error and the button remain.
    fireEvent.press(retry!);
    await settle();
    await settle();
    expect(listGets()).toBe(2);
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();
    expect(retryButton()).not.toBeNull();

    // Server back.
    listMode = 'ok';
    serverTrips = [TRIP_A];
    fireEvent.press(retryButton()!);
    await settle();
    await settle();
    expect(listGets()).toBe(3);
    expect(screen.getByText(TRIP_A.title)).toBeTruthy();
    expect(screen.queryByText(OFFLINE_TEXT)).toBeNull();
    expect(retryButton()).toBeNull();
    expect(control().props.refreshing).toBe(false);
  });

  it('is disabled while the retry request is loading and re-enabled when it fails again', async () => {
    listMode = 'offline';
    await openList();
    listMode = 'hold';
    fireEvent.press(retryButton()!);
    expect(listGets()).toBe(2);
    expect(retryButton()!.props.accessibilityState?.disabled).toBe(true);

    fireEvent.press(retryButton()!); // disabled: no extra request
    expect(listGets()).toBe(2);

    await act(async () => held[0].failOffline());
    await settle();
    expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy();
    expect(retryButton()!.props.accessibilityState?.disabled).toBe(false);
    expect(control().props.refreshing).toBe(false);
  });

  it('shows the labelled inline loading indicator while retrying, not only the pull spinner', async () => {
    listMode = 'offline';
    await openList();
    listMode = 'hold';
    fireEvent.press(retryButton()!);
    // Screen readers generally do not announce RefreshControl; the inline indicator carries the "Loading" label.
    expect(spinnerShown()).toBe(true);
    expect(control().props.refreshing).toBe(false);

    await act(async () => held[0].failOffline());
    await settle();
    expect(spinnerShown()).toBe(false);
  });
});
