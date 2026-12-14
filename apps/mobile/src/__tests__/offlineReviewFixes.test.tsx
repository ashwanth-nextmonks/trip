// WP-OFFLINE review fixes (mobile): no status lookup for a copy recorded from another server, remove-all keeps
// questions when it fails, accurate wording for interrupted copies, replaced servers and unmatched "deleted"
// answers, credentials never shown, and accessibility of the questions and notices. Synthetic data only; this is
// simulation (Jest), not evidence of device behaviour.
import { act, render, screen, waitFor } from '@testing-library/react-native';
import { AccessibilityInfo, StyleSheet } from 'react-native';

import { NOTICE_BG, OfflineCopyPrompts, askExplanation, dateInWords } from '../components/OfflineCopyPrompts';
import * as offline from '../offline';
import { destroyKey } from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { currentServer, downloadPackage, listCopies } from '../offline/package';
import { decideLater, getPrompts, publishOutcome, resetPrompts } from '../offline/prompts';
import { hostOf, planReconcile, serverKeyOf, type Ask, type AskReason } from '../offline/reconcile';
import { TripOverviewScreen } from '../screens/TripOverviewScreen';
import { INSTANCE, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs } from '../test-utils/session';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const DELETED_AT = '2026-10-20T10:00:00+00:00';
const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const statusPaths = () => mockFetch.mock.calls.map(([u]) => new URL(String(u)).pathname).filter((p) => p.endsWith('/status'));
const copyIds = async () => (await listCopies(offline.offlineStore)).map((c) => c.tripId).sort();
const announced = () => (AccessibilityInfo.announceForAccessibility as jest.Mock).mock.calls.map(([m]) => String(m));

beforeEach(async () => {
  mockFetch.mockReset();
  resetPrompts();
  await offline.removeAllOfflineData();
  jest.spyOn(AccessibilityInfo, 'announceForAccessibility').mockClear(); // a preset jest.fn: clear earlier tests' calls
});
afterEach(async () => {
  await act(async () => offline.removeAllOfflineData());
  await destroyKey(TRIP);
  await destroyKey(OTHER);
  jest.restoreAllMocks();
});

const baseAsk = (over: Partial<Ask> = {}): Ask => ({
  tripId: TRIP,
  serverKey: serverKeyOf(currentServer()),
  reason: 'not_found',
  title: 'Synthetic trip',
  startDate: '2026-10-21',
  endDate: '2026-10-27',
  host: 'api.synthetic.invalid',
  copyHost: 'api.synthetic.invalid',
  observedInstance: null,
  reportedDeleted: false,
  ...over,
});

// --- L4: a copy recorded from another URL or owner is never looked up on this server ---------------------------
describe('no status request for a copy recorded from another server (L4)', () => {
  it.each([
    ['another URL', { apiBaseUrl: 'https://old.synthetic.invalid', ownerId: currentServer().ownerId }],
    ['another owner', { apiBaseUrl: currentServer().apiBaseUrl, ownerId: 'someone-else' }],
  // WP-OFFLINE-GAPS: such a copy is now locked (policy B/C) and excluded from reconciliation, so it is no longer
  // asked about (a question would show another identity's trip title).
  ])('%s: the trip id is not sent; kept, locked, not asked', async (_n, server) => {
    await downloadAs(offline.offlineStore, fakeIo('a', TRIP, { server }), TRIP);
    mockFetch.mockResolvedValue(reply({ trip_id: TRIP, state: 'deleted', deleted_at: DELETED_AT, server_instance_id: INSTANCE }));
    await offline.reconcileOfflineCopies([]);
    expect(statusPaths()).toEqual([]);
    expect(mockFetch).not.toHaveBeenCalled();
    expect(await copyIds()).toEqual([TRIP]);
    expect((await listCopies(offline.offlineStore)).map((c) => c.kind)).toEqual(['locked']);
    expect(getPrompts().asks).toEqual([]);
  });

  it('a copy with an unknown (NULL) URL is still checked on the current server (unknown is not "elsewhere")', async () => {
    const statusOf = jest.fn(async () => ({ kind: 'not_found' as const }));
    const copy = { tripId: 'T1', title: 't', startDate: null, endDate: null, apiBaseUrl: null, ownerId: null, serverInstanceId: null };
    await planReconcile({ copies: [copy], listedIds: [], current: currentServer(), statusOf, decisions: [] });
    expect(statusOf).toHaveBeenCalledWith('T1');
  });
});

// --- L6: remove-all failing keeps the questions and "Decide later" --------------------------------------------
describe('remove all offline copies fails (BUSY while a download runs) (L6)', () => {
  it('the questions, notices and "Decide later" choices stay', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await downloadPackage(offline.offlineStore, fakeIo('a', OTHER), OTHER);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    const otherAsk = getPrompts().asks.find((a) => a.tripId === OTHER)!;
    decideLater(otherAsk);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);

    const io = fakeIo('b', TRIP);
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    io.onPart = () => held;
    const dl = downloadPackage(offline.offlineStore, io, TRIP);
    await new Promise((r) => setImmediate(r));
    await expect(offline.removeAllOfflineData()).rejects.toMatchObject({ code: 'BUSY' });

    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    publishOutcome({ asks: [otherAsk], removed: [], resolved: [] }, new Set([OTHER]));
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]); // "Decide later" still in force
    expect(await copyIds()).toEqual([TRIP, OTHER].sort());
    release();
    await dl;
  });
});

// --- L7: interrupted (staging-only) copies -------------------------------------------------------------------
describe('a copy whose download never finished (L7)', () => {
  async function interrupted() {
    const io = fakeIo('a', TRIP);
    io.fail = (name) => (name === 'places' ? new TypeError('Network request failed') : null);
    await expect(downloadPackage(offline.offlineStore, io, TRIP)).rejects.toThrow('Network request failed');
    expect((await listCopies(offline.offlineStore)).map((c) => (c.kind === 'readable' ? c.state : c.kind))).toEqual(['interrupted']);
  }

  it('"deleted" from the current server: kept, asked with an accurate reason, never auto-deleted', async () => {
    await interrupted();
    const before = [...mem.parts.keys()].sort();
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }));
    expect(await copyIds()).toEqual([TRIP]);
    expect([...mem.parts.keys()].sort()).toEqual(before);
    const [ask] = getPrompts().asks;
    expect(ask.reason).toBe('incomplete_copy');
    const text = askExplanation(ask);
    expect(text).toContain('This copy was not fully saved (its download did not finish)');
    expect(text).not.toContain('does not record which server');
  });
});

// --- L1 (safety): wording ---------------------------------------------------------------------------------------
describe('question wording (safety L1)', () => {
  const ALL: AskReason[] = ['not_found', 'unreachable', 'unauthorized', 'server_error', 'different_server', 'server_replaced', 'unknown_server', 'incomplete_copy'];

  it('same URL and owner, another instance id: says the server data appears replaced, naming the host', async () => {
    const actions = await planReconcile({
      copies: [{ tripId: 'T1', title: 't', startDate: null, endDate: null, ...{ apiBaseUrl: currentServer().apiBaseUrl, ownerId: currentServer().ownerId }, serverInstanceId: 'old-db' }],
      listedIds: [],
      current: currentServer(),
      statusOf: async () => ({ kind: 'deleted', serverInstanceId: 'new-db', deletedAt: DELETED_AT }),
      decisions: [],
    });
    expect(actions[0].type).toBe('ask');
    const ask = actions[0].type === 'ask' ? actions[0].ask : baseAsk();
    expect(ask.reason).toBe('server_replaced');
    expect(askExplanation(ask)).toContain(`The server’s data appears to have been replaced since this copy was saved (${hostOf(currentServer().apiBaseUrl)}).`);
  });

  it.each(['unknown_server', 'different_server', 'server_replaced', 'incomplete_copy'] as const)(
    'server answered "deleted" but the copy cannot be matched (%s): says so, and that it was not removed',
    (reason) => {
      const text = askExplanation(baseAsk({ reason, reportedDeleted: true }));
      expect(text).toContain(
        'The server you are connected to (api.synthetic.invalid) reports this trip as deleted, but this offline copy cannot be matched to that server, so it was not removed.',
      );
      expect(text).toContain('Your offline copy and saved bookings are still on this device.');
    },
  );

  it.each(ALL)('without a "deleted" answer (%s) the text never mentions a deletion', (reason) => {
    expect(askExplanation(baseAsk({ reason, reportedDeleted: false }))).not.toMatch(/delet/i);
    expect(askExplanation(baseAsk({ reason, reportedDeleted: undefined }))).not.toMatch(/delet/i);
  });

  it('the rendered card for a "deleted" answer from a replaced server', () => {
    publishOutcome({ asks: [baseAsk({ reason: 'server_replaced', reportedDeleted: true })], removed: [], resolved: [] });
    render(<OfflineCopyPrompts />);
    expect(screen.getByText(/reports this trip as deleted, but this offline copy cannot be matched to that server, so it was not removed\./)).toBeTruthy();
    expect(screen.getByText(/appears to have been replaced since this copy was saved \(api\.synthetic\.invalid\)/)).toBeTruthy();
  });
});

// --- L5 (safety): credentials in a URL are never shown -------------------------------------------------------
describe('hostOf strips user:password@ (safety L5)', () => {
  it.each([
    ['https://user:s3cret@api.synthetic.invalid/v1', 'api.synthetic.invalid'],
    ['https://user@api.synthetic.invalid:8443', 'api.synthetic.invalid:8443'],
    ['http://a:b@c@api.synthetic.invalid/x?y=1', 'api.synthetic.invalid'],
    ['https://api.synthetic.invalid/path@notuser', 'api.synthetic.invalid'],
    ['https://api.synthetic.invalid', 'api.synthetic.invalid'],
  ])('%s -> %s', (url, host) => {
    expect(hostOf(url)).toBe(host);
  });

  it('a copy saved from a URL with credentials: the question never shows them', async () => {
    const actions = await planReconcile({
      copies: [{ tripId: 'T1', title: 't', startDate: null, endDate: null, apiBaseUrl: 'https://user:s3cret@old.synthetic.invalid', ownerId: 'o', serverInstanceId: 'i' }],
      listedIds: [],
      current: { apiBaseUrl: 'https://admin:hunter2@api.synthetic.invalid', ownerId: 'o' },
      statusOf: async () => ({ kind: 'not_found' }),
      decisions: [],
    });
    const ask = actions[0].type === 'ask' ? actions[0].ask : baseAsk();
    expect([ask.host, ask.copyHost]).toEqual(['api.synthetic.invalid', 'old.synthetic.invalid']);
    expect(askExplanation(ask)).not.toMatch(/s3cret|hunter2|user|admin/);
  });
});

// --- L5 / L7 (reviewer, safety): accessibility ------------------------------------------------------------------
const luminance = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255).map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

describe('accessibility of questions and notices', () => {
  it('the Dismiss button stands out from the notice (>= 3:1) and its text is readable (>= 4.5:1)', () => {
    publishOutcome({ asks: [], removed: [{ tripId: TRIP, title: 'Synthetic trip' }], resolved: [] });
    render(<OfflineCopyPrompts />);
    const button = screen.getByRole('button', { name: 'Dismiss notice about Synthetic trip' });
    const bg = StyleSheet.flatten(button.props.style).backgroundColor as string;
    const label = screen.getByText('Dismiss');
    const fg = StyleSheet.flatten(label.props.style).color as string;
    expect(contrast(bg, NOTICE_BG)).toBeGreaterThanOrEqual(3);
    expect(contrast(fg, bg)).toBeGreaterThanOrEqual(4.5);
  });

  it('dates have a spoken label in words, read from the ISO local dates as they are', () => {
    publishOutcome({ asks: [baseAsk()], removed: [], resolved: [] });
    render(<OfflineCopyPrompts />);
    expect(screen.getByLabelText('21 October 2026 to 27 October 2026')).toBeTruthy();
    expect(screen.getByText('2026-10-21 → 2026-10-27')).toBeTruthy();
  });

  it.each([
    ['2026-10-21', '21 October 2026'],
    ['2026-01-01', '1 January 2026'],
    ['2024-02-29', '29 February 2024'],
    ['2026-02-29', '2026-02-29'], // not a date: left as it is, nothing invented
    ['2026-13-01', '2026-13-01'],
    ['2026-10-21T23:30:00-07:00', '2026-10-21T23:30:00-07:00'],
    ['', ''],
  ])('dateInWords(%p) = %p', (iso, words) => {
    expect(dateInWords(iso)).toBe(words);
  });

  it('the title is read once (in the heading), not again as a separate line', () => {
    publishOutcome({ asks: [baseAsk({ title: 'Synthetic trip' })], removed: [], resolved: [] });
    render(<OfflineCopyPrompts />);
    expect(screen.getByText('Keep Synthetic trip on this device?')).toBeTruthy();
    expect(screen.queryByText('Synthetic trip')).toBeNull();
  });
});

// --- L2 (safety): no announcement once the screen that started the check has gone -------------------------------
describe('announcements only while a screen shows the result (safety L2)', () => {
  const NOTICE = 'Trip vegas-pilot-2026 was deleted on the server; removed from this device.';

  function serverWithHeldStatus() {
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    let statusRequested!: () => void;
    const requested = new Promise<void>((r) => (statusRequested = r));
    mockFetch.mockImplementation(async (url: string) => {
      if (new URL(String(url)).pathname.endsWith('/status')) {
        statusRequested();
        await held;
        return reply({ trip_id: TRIP, state: 'deleted', deleted_at: DELETED_AT, server_instance_id: INSTANCE });
      }
      return reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404);
    });
    return { release, requested };
  }

  beforeEach(() => {
    const routerModule = jest.requireMock<{ useRouter: () => unknown }>('expo-router');
    jest.spyOn(routerModule, 'useRouter').mockReturnValue({ push: jest.fn(), replace: jest.fn(), back: jest.fn() });
  });

  it('TripOverviewScreen left before the status check finished: removed, notice kept, but not announced', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const s = serverWithHeldStatus();
    const view = render(<TripOverviewScreen tripId={TRIP} />);
    await act(async () => s.requested);
    view.unmount();
    s.release();
    await waitFor(async () => expect(await copyIds()).toEqual([]));
    await waitFor(() => expect(getPrompts().notices.map((n) => n.message)).toEqual([NOTICE]));
    expect(announced()).not.toContain(NOTICE);
  });

  it('positive control: still on the screen, the removal is announced once', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const s = serverWithHeldStatus();
    render(<TripOverviewScreen tripId={TRIP} />);
    await act(async () => s.requested);
    s.release();
    await waitFor(() => expect(screen.getByText(NOTICE)).toBeTruthy());
    expect(announced().filter((m) => m === NOTICE)).toHaveLength(1);
  });
});
