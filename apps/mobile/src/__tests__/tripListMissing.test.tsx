// WP-OFFLINE on the trip list: a copy whose trip is missing from the list is removed only after a confirmed deletion
// from the server it came from (with a notice); otherwise it is kept and the user is asked inline, with accessible
// Keep / Remove / Decide later. Uses the real expo-router Stack. Synthetic data only.
import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { router, Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import { AccessibilityInfo, Alert, RefreshControl, Text } from 'react-native';

import type { Trip } from '../api/types';
import * as offline from '../offline';
import { destroyKey } from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { currentServer, listCopies, type ServerIdentity } from '../offline/package';
import { getPrompts } from '../offline/prompts';
import { hostOf } from '../offline/reconcile';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, NOW, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs } from '../test-utils/session';

jest.unmock('expo-router');

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const LISTED: Trip = {
  id: '00000000-0000-4000-8000-0000000000e5',
  title: 'Synthetic listed trip',
  start_date: '2000-01-01',
  end_date: '2000-01-02',
  published_version_id: null,
  imported_version_id: null,
  open_draft_ids: [],
};
const TITLE = 'Synthetic missing trip';
const OTHER_TITLE = 'Synthetic second trip';
const HOST = hostOf(currentServer().apiBaseUrl)!;

// --- fake server -------------------------------------------------------------------------------------------------
const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const notFound = () => reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404);
type StatusReply = () => unknown;
const deletedHere: StatusReply = () => reply({ trip_id: TRIP, state: 'deleted', deleted_at: '2026-10-20T00:00:00+00:00', server_instance_id: INSTANCE });

let serverTrips: Trip[] = [];
let listOffline = false;
let status: Record<string, StatusReply> = {};

beforeEach(() => {
  serverTrips = [LISTED];
  listOffline = false;
  status = {};
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
    const { pathname } = new URL(String(url));
    if ((init?.method ?? 'GET') !== 'GET') return new Promise(() => {});
    if (pathname === '/v1/trips') {
      if (listOffline) throw new TypeError('Network request failed');
      return reply([...serverTrips]);
    }
    const m = /^\/v1\/trips\/([^/]+)\/status$/.exec(pathname);
    if (m) return (status[decodeURIComponent(m[1])] ?? notFound)();
    return new Promise(() => {});
  });
  jest.spyOn(AccessibilityInfo, 'announceForAccessibility').mockClear(); // a preset jest.fn: clear earlier tests' calls
});
afterEach(async () => {
  await act(async () => offline.removeAllOfflineData());
  await destroyKey(TRIP);
  await destroyKey(OTHER);
  jest.restoreAllMocks();
  jest.useRealTimers();
});

const statusCalls = (id: string) =>
  mockFetch.mock.calls.filter(([u]) => new URL(String(u)).pathname === `/v1/trips/${id}/status`).length;
const settle = async () => {
  for (let i = 0; i < 6; i++) await act(async () => {});
};
const copyIds = async () => (await listCopies(offline.offlineStore)).map((c) => c.tripId).sort();

async function seed(tripId: string, title: string, server?: ServerIdentity) {
  const io = fakeIo('a', tripId, { server });
  io.current.manifest.title = title;
  await act(async () => void (await downloadAs(offline.offlineStore, io, tripId)));
}

async function openList() {
  const app = renderRouter(
    { _layout: () => <Stack />, index: TripListScreen, other: () => <Text>Other stub</Text> },
    { initialUrl: '/' },
  );
  jest.setSystemTime(NOW);
  await settle();
  return app;
}

async function pull() {
  await act(async () => {
    await screen.UNSAFE_getByType(RefreshControl).props.onRefresh();
  });
  await settle();
}

const keepButton = (title = TITLE) => screen.queryByRole('button', { name: `Keep ${title} on this device` });
const announced = () => (AccessibilityInfo.announceForAccessibility as jest.Mock).mock.calls.map(([m]) => m as string);

describe('a copy whose trip is missing from the list', () => {
  it('(b) without confirmation: kept and asked inline, naming the trip and its dates, with accessible choices', async () => {
    await seed(TRIP, TITLE);
    await openList();
    await waitFor(() => expect(keepButton()).toBeTruthy());

    expect(await copyIds()).toEqual([TRIP]);
    expect(screen.getByText('Saved on this device')).toBeTruthy();
    expect(screen.getByRole('button', { name: `Open offline copy: ${TITLE}` })).toBeTruthy();
    expect(screen.getByText(`Keep ${TITLE} on this device?`)).toBeTruthy();
    expect(screen.getByText('2026-10-21 → 2026-10-27')).toBeTruthy();
    expect(screen.getByText(new RegExp(`This trip was not found on the server you are connected to \\(${HOST.replace(/[.]/g, '\\.')}\\)`))).toBeTruthy();
    expect(screen.getByText(/Your offline copy and saved bookings are still on this device/)).toBeTruthy();
    expect(screen.queryByText(/was deleted/)).toBeNull(); // never claims a deletion
    // Visible labels, and screen-reader labels that say which trip they act on.
    expect(screen.getByText('Keep on this device')).toBeTruthy();
    expect(screen.getByText('Remove from this device')).toBeTruthy();
    expect(screen.getByText('Decide later')).toBeTruthy();
    for (const name of [`Keep ${TITLE} on this device`, `Remove ${TITLE} from this device`, `Decide later about ${TITLE}`]) {
      const b = screen.getByRole('button', { name });
      expect(b.props.accessibilityRole).toBe('button');
      expect(b.props.accessibilityLabel).toBe(name);
    }
    // Announced exactly once (no live region as well, which would make TalkBack read it twice).
    expect(screen.UNSAFE_queryAllByProps({ accessibilityLiveRegion: 'polite' })).toHaveLength(0);
    expect(announced().filter((m) => m === `Offline copy of ${TITLE} needs your decision. It has not been removed.`)).toHaveLength(1);
    expect(statusCalls(TRIP)).toBe(1);
  });

  it('(a) confirmed deletion by the same server: copy and bookings removed, dismissible announced notice', async () => {
    await seed(TRIP, TITLE);
    status[TRIP] = deletedHere;
    await openList();
    const notice = `Trip ${TITLE} was deleted on the server; removed from this device.`;
    await waitFor(() => expect(screen.getByText(notice)).toBeTruthy());
    expect(await copyIds()).toEqual([]);
    expect(mem.parts.size).toBe(0); // bookings part included
    expect(screen.queryByText('Saved on this device')).toBeNull();
    expect(keepButton()).toBeNull();
    expect(announced().filter((m) => m === notice)).toHaveLength(1); // once, and no live region reading it again
    expect(screen.UNSAFE_queryAllByProps({ accessibilityLiveRegion: 'polite' })).toHaveLength(0);
    fireEvent.press(screen.getByRole('button', { name: `Dismiss notice about ${TITLE}` }));
    expect(screen.queryByText(notice)).toBeNull();
  });

  it('(c) an empty list deletes nothing and asks about each copy', async () => {
    serverTrips = [];
    await seed(TRIP, TITLE);
    await seed(OTHER, OTHER_TITLE);
    await openList();
    await waitFor(() => expect(keepButton(OTHER_TITLE)).toBeTruthy());
    expect(keepButton()).toBeTruthy();
    expect(await copyIds()).toEqual([TRIP, OTHER].sort());
  });

  // WP-OFFLINE-GAPS (policy C): a copy from another server is locked and excluded from reconciliation. It is kept
  // and shown only as a generic locked row; no question (which would show its title), no status request.
  it('(d) copy from another server: kept as a generic locked row, not asked, even though this server says "deleted"', async () => {
    await seed(TRIP, TITLE, { apiBaseUrl: 'https://old.synthetic.invalid', ownerId: currentServer().ownerId });
    status[TRIP] = deletedHere;
    await openList();
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(keepButton()).toBeNull();
    expect(statusCalls(TRIP)).toBe(0);
    expect(screen.queryByText(new RegExp(TITLE))).toBeNull();
    expect(screen.queryByText(/was deleted/)).toBeNull();
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('status "active" (partial list): kept silently, no question', async () => {
    await seed(TRIP, TITLE);
    status[TRIP] = () => reply({ trip_id: TRIP, state: 'active', deleted_at: null, server_instance_id: INSTANCE });
    await openList();
    await settle();
    expect(statusCalls(TRIP)).toBe(1);
    expect(keepButton()).toBeNull();
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('a failed list checks nothing and deletes nothing', async () => {
    listOffline = true;
    await seed(TRIP, TITLE);
    status[TRIP] = deletedHere;
    await openList();
    await settle();
    expect(statusCalls(TRIP)).toBe(0);
    expect(keepButton()).toBeNull();
    expect(await copyIds()).toEqual([TRIP]);
  });
});

// The list is the stack root and stays mounted under pushed screens (SOS, a live trip). A check that finishes while
// another screen is in front must not speak over it; the result is shown (not announced again) when the list is back.
describe('announcements only while the list is focused', () => {
  const decisionMsg = `Offline copy of ${TITLE} needs your decision. It has not been removed.`;
  const noticeMsg = `Trip ${TITLE} was deleted on the server; removed from this device.`;

  async function blurDuringCheck(answer: StatusReply) {
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    status[TRIP] = () => held.then(answer);
    await openList();
    await waitFor(() => expect(statusCalls(TRIP)).toBe(1)); // the check is running
    await act(async () => router.push('/other'));
    await settle();
    expect(screen.getByText('Other stub')).toBeTruthy();
    status[TRIP] = answer; // later checks (refetch on refocus) answer at once
    await act(async () => release());
    await settle();
  }

  it('a question found while another screen is in front is not announced, and is shown when the list is back', async () => {
    await seed(TRIP, TITLE);
    await blurDuringCheck(notFound);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]); // kept, just not spoken
    expect(announced()).toEqual([]);

    await act(async () => router.back());
    await settle();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    expect(announced()).toEqual([]); // not announced on return either: it is on screen, in reading order
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('a removal notice made while another screen is in front is not announced, and is shown when the list is back', async () => {
    await seed(TRIP, TITLE);
    await blurDuringCheck(deletedHere);
    expect(await copyIds()).toEqual([]);
    expect(announced()).toEqual([]);

    await act(async () => router.back());
    await settle();
    await waitFor(() => expect(screen.getByText(noticeMsg)).toBeTruthy());
    expect(announced()).toEqual([]);
  });

  it('while focused the same results are still announced once', async () => {
    await seed(TRIP, TITLE);
    await openList();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    expect(announced().filter((m) => m === decisionMsg)).toHaveLength(1);
  });
});

describe('answers', () => {
  it('(g) Keep: not asked again on refresh (also when the reason flips); asked again after the trip was seen and went missing', async () => {
    await seed(TRIP, TITLE);
    await openList();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    fireEvent.press(keepButton()!);
    await settle();
    expect(keepButton()).toBeNull();
    expect(mem.decisions.size).toBe(1);

    await pull(); // 404 again
    expect(keepButton()).toBeNull();
    status[TRIP] = () => reply(null, 503); // reason flips: not a change of server state
    await pull();
    expect(keepButton()).toBeNull();
    status[TRIP] = () => Promise.reject(new TypeError('Network request failed'));
    await pull();
    expect(keepButton()).toBeNull();
    expect(statusCalls(TRIP)).toBe(4);
    expect(await copyIds()).toEqual([TRIP]);

    serverTrips = [LISTED, { ...LISTED, id: TRIP, title: TITLE }]; // seen on the server again
    await pull();
    expect(mem.decisions.size).toBe(0);
    serverTrips = [LISTED]; // and missing again
    await pull();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('(h) Remove: confirmed, then the copy and its bookings are gone and the decision cleared', async () => {
    await seed(TRIP, TITLE);
    await openList();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    await act(async () => offline.offlineStore.putDecision({ trip_id: TRIP, server_key: 'elsewhere', server_instance_id: null, decided_at: NOW.toISOString() }));
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    fireEvent.press(screen.getByRole('button', { name: `Remove ${TITLE} from this device` }));
    expect(await copyIds()).toEqual([TRIP]); // nothing until confirmed
    const [title, message, buttons] = alert.mock.calls[0];
    expect(title).toBe('Remove offline copy?');
    expect(message).toContain(TITLE);
    await act(async () => buttons!.find((b) => b.style === 'destructive')!.onPress!());
    await settle();
    expect(await copyIds()).toEqual([]);
    expect(mem.parts.size).toBe(0);
    expect(mem.decisions.size).toBe(0);
    expect(keepButton()).toBeNull();
    expect(screen.queryByText('Saved on this device')).toBeNull();
  });

  it('Remove, then Cancel: nothing deleted and the question stays', async () => {
    await seed(TRIP, TITLE);
    await openList();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    fireEvent.press(screen.getByRole('button', { name: `Remove ${TITLE} from this device` }));
    const cancel = alert.mock.calls[0][2]!.find((b) => b.style === 'cancel')!;
    await act(async () => cancel.onPress?.());
    expect(await copyIds()).toEqual([TRIP]);
    expect(keepButton()).toBeTruthy();
  });

  it('Decide later: hidden for the session, nothing deleted or stored, not re-asked on refresh', async () => {
    await seed(TRIP, TITLE);
    await openList();
    await waitFor(() => expect(keepButton()).toBeTruthy());
    fireEvent.press(screen.getByRole('button', { name: `Decide later about ${TITLE}` }));
    expect(keepButton()).toBeNull();
    expect(mem.decisions.size).toBe(0);
    await pull();
    expect(keepButton()).toBeNull();
    expect(getPrompts().asks).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);
  });
});
