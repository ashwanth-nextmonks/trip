// Adversarial QA for WP-OFFLINE (mobile). Rule under test: an offline copy and its bookings are removed automatically
// ONLY on a positive "deleted" from GET /v1/trips/{id}/status for that trip id, from the same server identity
// (API base URL, owner, server instance id) stored on the copy. Everything else keeps the copy and asks. These tests
// try to trick that rule: look-alike URLs and ids, odd bodies, stalled responses, overlapping runs, and screen
// flows. Synthetic data only; this is simulation (Jest), not evidence of device behaviour.
import { act, screen, waitFor } from '@testing-library/react-native';
import { Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import { AccessibilityInfo, RefreshControl, Text } from 'react-native';

import { STATUS_TIMEOUT_MS, getTripStatus, parseTripStatus, type TripStatusResult } from '../api/client';
import type { Trip } from '../api/types';
import { OfflineCopyPrompts } from '../components/OfflineCopyPrompts';
import * as offline from '../offline';
import { destroyKey } from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { currentServer, downloadPackage, listCopies, type ServerIdentity } from '../offline/package';
import { decideLater, getPrompts, publishOutcome, registerPromptViewer, resetPrompts } from '../offline/prompts';
import { planReconcile, serverKeyOf, type Ask, type CopyForPlan, type ReconcileAction, type StatusOf } from '../offline/reconcile';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, NOW, OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs, setTestAccess, testBinding } from '../test-utils/session';

jest.unmock('expo-router');

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const CUR: ServerIdentity = { apiBaseUrl: 'https://api.synthetic.invalid', ownerId: 'owner-1' };
const DELETED_AT = '2000-01-03T00:00:00+00:00';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const notFound = () => reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404);
const deletedBody = { trip_id: TRIP, state: 'deleted', deleted_at: '2026-10-20T10:00:00+00:00', server_instance_id: INSTANCE };

const copy = (over: Partial<CopyForPlan> = {}): CopyForPlan => ({
  tripId: 'T1',
  title: 'Synthetic trip',
  startDate: '2000-01-01',
  endDate: '2000-01-02',
  apiBaseUrl: CUR.apiBaseUrl,
  ownerId: CUR.ownerId,
  serverInstanceId: 'I1',
  ...over,
});
const deletedAnswer = (instance = 'I1'): StatusOf => async () => ({ kind: 'deleted', serverInstanceId: instance, deletedAt: DELETED_AT });
const removals = (as: ReconcileAction[]) => as.filter((a) => a.type === 'remove_confirmed');
const copyIds = async () => (await listCopies(offline.offlineStore)).map((c) => c.tripId).sort();

/** A status call held open until the test releases it; `called` resolves once the request has started. */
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

beforeEach(async () => {
  mockFetch.mockReset();
  resetPrompts();
  await offline.removeAllOfflineData();
});
afterEach(async () => {
  jest.useRealTimers();
  await act(async () => offline.removeAllOfflineData());
  await destroyKey(TRIP);
  await destroyKey(OTHER);
  jest.restoreAllMocks();
});

// --- 1. look-alike server identities never confirm ------------------------------------------------------------
describe('identity look-alikes: a matching "deleted" answer from a not-exactly-equal identity asks, never deletes', () => {
  it.each([
    ['trailing slash on the copy URL', { apiBaseUrl: 'https://api.synthetic.invalid/' }],
    ['upper-case host', { apiBaseUrl: 'https://API.synthetic.invalid' }],
    ['upper-case scheme', { apiBaseUrl: 'HTTPS://api.synthetic.invalid' }],
    ['http instead of https', { apiBaseUrl: 'http://api.synthetic.invalid' }],
    ['explicit default port', { apiBaseUrl: 'https://api.synthetic.invalid:443' }],
    ['other port', { apiBaseUrl: 'https://api.synthetic.invalid:8443' }],
    ['path prefix', { apiBaseUrl: 'https://api.synthetic.invalid/v1' }],
    ['leading whitespace', { apiBaseUrl: ' https://api.synthetic.invalid' }],
    ['userinfo prefix', { apiBaseUrl: 'https://x@api.synthetic.invalid' }],
    ['suffix-confusable host', { apiBaseUrl: 'https://api.synthetic.invalid.evil.invalid' }],
    ['empty URL', { apiBaseUrl: '' }],
    ['owner differs in case', { ownerId: 'Owner-1' }],
    ['owner with trailing space', { ownerId: 'owner-1 ' }],
    ['empty owner', { ownerId: '' }],
    ['instance differs in case', { serverInstanceId: 'i1' }],
    ['instance with surrounding whitespace', { serverInstanceId: ' I1 ' }],
    ['instance with a trailing newline', { serverInstanceId: 'I1\n' }],
  ] as const)('%s', async (_n, over) => {
    const actions = await planReconcile({ copies: [copy(over)], listedIds: [], current: CUR, statusOf: deletedAnswer('I1'), decisions: [] });
    expect(removals(actions)).toEqual([]);
    expect(actions.map((a) => a.type)).toEqual(['ask']);
  });

  it('the trip id must match exactly: a listed id in another case does not count as listed, and still nothing is removed', async () => {
    const statusOf = jest.fn<Promise<TripStatusResult>, [string]>(async () => ({ kind: 'not_found' }));
    const actions = await planReconcile({ copies: [copy({ tripId: 'abc-DEF' })], listedIds: ['ABC-def'], current: CUR, statusOf, decisions: [] });
    expect(statusOf).toHaveBeenCalledWith('abc-DEF');
    expect(actions.map((a) => a.type)).toEqual(['ask']);
  });

  it('a keep decision stored for a look-alike server key does not apply to the current server', async () => {
    const lookAlike = serverKeyOf({ apiBaseUrl: `${CUR.apiBaseUrl}/`, ownerId: CUR.ownerId });
    expect(lookAlike).not.toBe(serverKeyOf(CUR));
    const actions = await planReconcile({
      copies: [copy()],
      listedIds: [],
      current: CUR,
      statusOf: async () => ({ kind: 'not_found' }),
      decisions: [{ trip_id: 'T1', server_key: lookAlike, server_instance_id: null, decided_at: DELETED_AT }],
    });
    expect(actions.map((a) => a.type)).toEqual(['ask']);
  });

  it('a copy recorded through the real download path matches the current server after trailing-slash normalisation only', async () => {
    await downloadAs(offline.offlineStore, fakeIo('a', TRIP, { server: { ...currentServer(), apiBaseUrl: `${currentServer().apiBaseUrl}///` } }), TRIP);
    expect((await listCopies(offline.offlineStore))[0]).toMatchObject({ kind: 'readable', apiBaseUrl: currentServer().apiBaseUrl });
    await downloadAs(
      offline.offlineStore,
      fakeIo('a', OTHER, { server: { ...currentServer(), apiBaseUrl: currentServer().apiBaseUrl.toUpperCase() } }),
      OTHER,
    );
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }));
    expect(await copyIds()).toEqual([OTHER]); // TRIP confirmed; the upper-case URL copy is a different server
    // WP-OFFLINE-GAPS (policy C): that copy is locked and excluded from reconciliation, so it is not asked about.
    expect((await listCopies(offline.offlineStore)).map((c) => c.kind)).toEqual(['locked']);
    expect(getPrompts().asks).toEqual([]);
  });
});

// --- 2. hostile status bodies ----------------------------------------------------------------------------------
describe('parseTripStatus: hostile bodies are never a deletion', () => {
  const polluted = JSON.parse(`{"__proto__": {"state": "deleted"}, "trip_id": "${TRIP}", "deleted_at": "${DELETED_AT}", "server_instance_id": "${INSTANCE}"}`);
  it.each([
    ['state "DELETED"', { ...deletedBody, state: 'DELETED' }],
    ['state "Deleted"', { ...deletedBody, state: 'Deleted' }],
    ['state " deleted"', { ...deletedBody, state: ' deleted' }],
    ['state as array', { ...deletedBody, state: ['deleted'] }],
    ['state missing', { ...deletedBody, state: undefined }],
    ['deleted_at null with state deleted', { ...deletedBody, deleted_at: null }],
    ['deleted_at empty string', { ...deletedBody, deleted_at: '' }],
    ['deleted_at whitespace', { ...deletedBody, deleted_at: '   ' }],
    ['deleted_at as a number', { ...deletedBody, deleted_at: 1_700_000_000 }],
    ['deleted_at as an object', { ...deletedBody, deleted_at: {} }],
    ['instance id whitespace', { ...deletedBody, server_instance_id: '\t\n ' }],
    ['instance id empty', { ...deletedBody, server_instance_id: '' }],
    ['instance id as an array', { ...deletedBody, server_instance_id: [INSTANCE] }],
    ['instance id as an object', { ...deletedBody, server_instance_id: { id: INSTANCE } }],
    ['instance id true', { ...deletedBody, server_instance_id: true }],
    ['instance id null', { ...deletedBody, server_instance_id: null }],
    ['trip id upper-case', { ...deletedBody, trip_id: TRIP.toUpperCase() }],
    ['trip id with a trailing space', { ...deletedBody, trip_id: `${TRIP} ` }],
    ['trip id percent-encoded', { ...deletedBody, trip_id: encodeURIComponent(`${TRIP}/`) }],
    ['trip id as a list', { ...deletedBody, trip_id: [TRIP] }],
    ['state only through the prototype', polluted],
    ['an HTML proxy page string', '<html><body>Please log in to the Wi-Fi</body></html>'],
    ['the bare word deleted', 'deleted'],
    ['a number', 404],
    ['true', true],
    ['a wrapped answer', { data: deletedBody }],
    ['a list of answers', [deletedBody, deletedBody]],
  ])('%s', (_n, body) => {
    expect(parseTripStatus(body, TRIP)).toEqual({ kind: 'error' });
  });

  it('extra fields neither break nor override a well-formed answer', () => {
    const body = { ...deletedBody, state_v2: 'active', server_instance: 'other', note: 'x'.repeat(10_000) };
    expect(parseTripStatus(body, TRIP)).toEqual({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: deletedBody.deleted_at });
  });
});

describe('getTripStatus: odd transport outcomes', () => {
  it('200 with an HTML proxy page (JSON parse fails) is an error, not a deletion', async () => {
    mockFetch.mockResolvedValue({ ok: true, status: 200, json: async () => Promise.reject(new SyntaxError('Unexpected token <')) });
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'error' });
  });

  it('200 with a huge unrelated JSON array is an error', async () => {
    mockFetch.mockResolvedValue(reply(Array.from({ length: 200_000 }, () => deletedBody)));
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'error' });
  });

  it('a 404 whose body also looks like a deletion is "not found" only', async () => {
    mockFetch.mockResolvedValue(reply({ ...deletedBody, detail: { code: 'TRIP_NOT_FOUND', message: 'x' } }, 404));
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'not_found' });
  });

  it.each([201, 202, 203, 206])('a non-200 success (%i) carrying a deletion body is still parsed strictly (same trip id required)', async (code) => {
    mockFetch.mockResolvedValue(reply({ ...deletedBody, trip_id: 'someone-else' }, code));
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'error' });
  });

  it('204 No Content is an error', async () => {
    mockFetch.mockResolvedValue({ ok: true, status: 204, json: async () => null });
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'error' });
  });

  it('headers arrive but the body read stalls: gives up at the timeout as "unreachable"', async () => {
    jest.useFakeTimers();
    mockFetch.mockResolvedValue({ ok: true, status: 200, json: () => new Promise(() => {}) });
    const p = getTripStatus(TRIP);
    await jest.advanceTimersByTimeAsync(STATUS_TIMEOUT_MS);
    expect(await p).toEqual({ kind: 'unreachable' });
  });

  it('a "deleted" that arrives after the timeout is ignored', async () => {
    jest.useFakeTimers();
    let late!: (v: unknown) => void;
    mockFetch.mockImplementation(() => new Promise((r) => (late = r)));
    const p = getTripStatus(TRIP, 1_000);
    await jest.advanceTimersByTimeAsync(1_000);
    late(reply(deletedBody));
    expect(await p).toEqual({ kind: 'unreachable' });
  });

  it('a trip id with path characters is encoded and must be echoed back exactly', async () => {
    const odd = '../../admin?x=1#frag é';
    mockFetch.mockResolvedValue(reply({ ...deletedBody, trip_id: odd }));
    expect(await getTripStatus(odd)).toMatchObject({ kind: 'deleted' });
    expect(new URL(String(mockFetch.mock.calls[0][0])).pathname).toBe(`/v1/trips/${encodeURIComponent(odd)}/status`);
    mockFetch.mockResolvedValue(reply({ ...deletedBody, trip_id: '../../admin?x=1#frag e' }));
    expect(await getTripStatus(odd)).toEqual({ kind: 'error' });
  });
});

// --- 3. end to end through the real client and store ------------------------------------------------------------
describe('end to end: hostile status responses keep the copy', () => {
  it.each([
    ['state "DELETED"', () => reply({ ...deletedBody, state: 'DELETED' })],
    ['deleted_at null', () => reply({ ...deletedBody, deleted_at: null })],
    ['instance id whitespace', () => reply({ ...deletedBody, server_instance_id: '  ' })],
    ['instance id numeric', () => reply({ ...deletedBody, server_instance_id: 1 })],
    ['instance id differs in case', () => reply({ ...deletedBody, server_instance_id: INSTANCE.toUpperCase() })],
    ['trip id differs in case', () => reply({ ...deletedBody, trip_id: TRIP.toUpperCase() })],
    ['HTML 200', () => ({ ok: true, status: 200, json: async () => Promise.reject(new SyntaxError('<')) })],
    ['proxy 404 without our code', () => reply('<html>Not Found</html>', 404)],
    ['429', () => reply({ detail: { code: 'RATE_LIMITED', message: 'x' } }, 429)],
    ['fetch throws a non-Error', () => Promise.reject('boom')],
  ])('%s: kept, bookings part intact, asked', async (_n, res) => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const before = [...mem.parts.keys()].sort();
    mockFetch.mockImplementation(async () => res());
    await offline.reconcileOfflineCopies([]);
    expect(await copyIds()).toEqual([TRIP]);
    expect([...mem.parts.keys()].sort()).toEqual(before);
    expect(before.some((k) => k.endsWith('|bookings'))).toBe(true);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    expect(getPrompts().notices).toEqual([]);
  });

  it('a status call that never resolves: after the timeout, kept and asked (fake timers)', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await downloadPackage(offline.offlineStore, fakeIo('a', OTHER), OTHER);
    jest.useFakeTimers();
    mockFetch.mockImplementation(() => new Promise(() => {}));
    const run = offline.reconcileOfflineCopies([]);
    await jest.advanceTimersByTimeAsync(STATUS_TIMEOUT_MS - 1);
    expect(getPrompts().asks).toEqual([]); // nothing decided yet
    await jest.advanceTimersByTimeAsync(1);
    await run;
    expect(await copyIds()).toEqual([TRIP, OTHER].sort());
    expect(getPrompts().asks.map((a) => a.reason)).toEqual(['unreachable', 'unreachable']);
  });

  it('only the trip whose own answer matches is removed; a deletion answer for one trip never removes another', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await downloadPackage(offline.offlineStore, fakeIo('a', OTHER), OTHER);
    // A misbehaving server answers every status request with TRIP's deletion.
    mockFetch.mockImplementation(async () => reply(deletedBody));
    await offline.reconcileOfflineCopies([]);
    expect(await copyIds()).toEqual([OTHER]);
    expect(getPrompts().asks.map((a) => [a.tripId, a.reason])).toEqual([[OTHER, 'server_error']]);
  });
});

// --- 4. races and lifecycles ----------------------------------------------------------------------------------
describe('overlapping runs and user actions', () => {
  it('two overlapping runs, the older finishing last with a confirmed deletion: removed once, notice shown, no stale question', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const older = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' })); // newer: asks
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    g.release({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT });
    const res = await older;
    expect(res?.removed.map((r) => r.tripId)).toEqual([TRIP]);
    expect(await copyIds()).toEqual([]);
    expect(getPrompts().asks).toEqual([]);
    expect(getPrompts().notices.map((n) => n.tripId)).toEqual([TRIP]);
  });

  it('two overlapping runs, the newer one removing: the older 404 finishing last raises no question', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const older = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }));
    g.release({ kind: 'not_found' });
    await older;
    expect(await copyIds()).toEqual([]);
    expect(getPrompts().asks).toEqual([]);
    expect(getPrompts().notices.map((n) => n.tripId)).toEqual([TRIP]);
  });

  it('ten concurrent runs with confirmed deletions remove the copy once and report it once', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const del = jest.spyOn(mem, 'deleteTrip');
    const results = await Promise.all(
      Array.from({ length: 10 }, () => offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }))),
    );
    expect(results.flatMap((r) => r?.removed ?? []).map((r) => r.tripId)).toEqual([TRIP]);
    expect(getPrompts().notices).toHaveLength(1);
    expect(del.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(await copyIds()).toEqual([]);
  });

  it('Remove while a status call is pending, which then confirms the deletion: no notice for a copy the user removed, no error', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await offline.removeCopyAfterAsk(TRIP);
    g.release({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT });
    const res = await run;
    expect(res).not.toBeNull();
    expect(res?.removed).toEqual([]);
    expect(res?.failed).toEqual([]);
    expect(getPrompts().notices).toEqual([]);
    expect(await copyIds()).toEqual([]);
  });

  it('a download of the same trip racing a confirmed-deletion run: the removal waits out the download and is reported as failed, copy kept', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const io = fakeIo('b', TRIP);
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    let first = true;
    io.onPart = async () => {
      if (first) {
        first = false;
        await held;
      }
    };
    const dl = downloadPackage(offline.offlineStore, io, TRIP);
    await new Promise((r) => setImmediate(r));
    const res = await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }));
    release();
    await dl;
    expect(res?.failed).toEqual([TRIP]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('Keep, then remove every copy, then re-download: the old decision is gone and a 404 asks again', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    await offline.keepCopy(getPrompts().asks[0]);
    expect(mem.decisions.size).toBe(1);
    await offline.removeAllOfflineData();
    expect(mem.decisions.size).toBe(0);
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('Keep is per server key: the same copy seen through another owner asks again', async () => {
    const asks: Ask[] = [];
    const statusOf: StatusOf = async () => ({ kind: 'not_found' });
    const c = copy({ serverInstanceId: null });
    const first = await planReconcile({ copies: [c], listedIds: [], current: CUR, statusOf, decisions: [] });
    if (first[0].type === 'ask') asks.push(first[0].ask);
    const d = { trip_id: 'T1', server_key: asks[0].serverKey, server_instance_id: null, decided_at: DELETED_AT };
    const same = await planReconcile({ copies: [c], listedIds: [], current: CUR, statusOf, decisions: [d] });
    expect(same.map((a) => a.type)).toEqual(['keep']);
    const other = await planReconcile({ copies: [c], listedIds: [], current: { ...CUR, ownerId: 'owner-2' }, statusOf, decisions: [d] });
    expect(other.map((a) => a.type)).toEqual(['ask']);
  });

  it('Keep never makes a later matching "deleted" a no-op: the confirmed deletion still removes (rule wins over keep)', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    await offline.keepCopy(getPrompts().asks[0]);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }));
    expect(await copyIds()).toEqual([]);
    expect(mem.decisions.size).toBe(0);
  });
});

// Review fix M1 (QA BUG-1/2/3): the run acts on the device state at apply time, not on the snapshot it planned from.
describe('state changes while a status call is pending (QA BUG-1/2/3 reproducers)', () => {
  let stopViewing: () => void;
  beforeEach(() => {
    stopViewing = registerPromptViewer(null); // as if the trip list were on screen, so announcements are observable
    jest.spyOn(AccessibilityInfo, 'announceForAccessibility').mockClear(); // a preset jest.fn: clear earlier tests' calls
  });
  afterEach(() => stopViewing());
  const decisionAnnouncements = () =>
    (AccessibilityInfo.announceForAccessibility as jest.Mock).mock.calls.map(([m]) => String(m)).filter((m) => /needs your decision/.test(m));

  it('BUG-1: Keep during the pending status call => after the run, no question is shown or announced', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    const ask = getPrompts().asks[0];
    (AccessibilityInfo.announceForAccessibility as jest.Mock).mockClear();
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await offline.keepCopy(ask);
    g.release({ kind: 'not_found' });
    await run;
    expect(getPrompts().asks).toEqual([]);
    expect(decisionAnnouncements()).toEqual([]);
    expect([...mem.decisions.values()].map((d) => d.trip_id)).toEqual([TRIP]); // the Keep still stands
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('BUG-1b: a Keep saved during the run is not undone by a planned "clear stale decision"', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const replaced = (id: string): TripStatusResult => ({ kind: 'deleted', serverInstanceId: id, deletedAt: DELETED_AT });
    await offline.reconcileOfflineCopies([], async () => replaced('reset-db-1'));
    const ask = getPrompts().asks[0];
    await offline.keepCopy(ask); // decision against reset-db-1
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await offline.keepCopy({ ...ask, observedInstance: 'reset-db-2' }); // the user answers again meanwhile
    g.release(replaced('reset-db-2')); // the plan: the old decision is stale, clear it and ask
    await run;
    expect([...mem.decisions.values()].map((d) => d.server_instance_id)).toEqual(['reset-db-2']);
    expect(getPrompts().asks).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('BUG-2: removeCopyAfterAsk during the pending status call => no question and no "needs your decision" announcement', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await offline.removeCopyAfterAsk(TRIP);
    g.release({ kind: 'not_found' });
    const res = await run;
    expect(res?.asks).toEqual([]);
    expect(getPrompts().asks).toEqual([]);
    expect(decisionAnnouncements()).toEqual([]);
    expect(await copyIds()).toEqual([]);
  });

  // WP-OFFLINE-GAPS: a download is recorded with the VERIFIED instance, so "restored-db-2" first has to be verified
  // (a new generation). The existing copy then belongs to another server: the re-download is refused (LOCKED) without
  // touching it, and the pending run of the previous identity removes nothing and asks nothing (previously: the
  // copy was re-downloaded from restored-db-2 and asked about as "server_replaced").
  it('BUG-3: server re-verified as "restored-db-2" during the pending call, then "deleted" for the OLD instance => kept, not asked', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    setTestAccess('verified', testBinding({ server_instance_id: 'restored-db-2' }));
    await expect(downloadPackage(offline.offlineStore, fakeIo('b', TRIP, { instance: 'restored-db-2' }), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    const partsBefore = [...mem.parts.keys()].sort();
    g.release({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT });
    const res = await run;
    expect(res?.removed).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);
    expect((await listCopies(offline.offlineStore)).map((c) => c.kind)).toEqual(['locked']);
    expect([...mem.parts.keys()].sort()).toEqual(partsBefore); // bookings part included
    expect(getPrompts().asks).toEqual([]);
    expect(getPrompts().notices).toEqual([]);
  });

  // Documented in docs/OFFLINE_PACKAGE.md ("Unfinished downloads on a confirmed deletion"): pins that behaviour.
  it('a confirmed deletion of the active copy also removes an unfinished download of the same trip (documented)', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const newer = fakeIo('b', TRIP);
    newer.fail = (name) => (name === 'places' ? new TypeError('Network request failed') : null);
    await expect(downloadPackage(offline.offlineStore, newer, TRIP)).rejects.toThrow();
    expect((await mem.listAll()).map((r) => r.state).sort()).toEqual(['active', 'staging']);
    const res = await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: DELETED_AT }));
    expect(res?.removed.map((r) => r.tripId)).toEqual([TRIP]);
    expect(await mem.listAll()).toEqual([]);
    expect(mem.parts.size).toBe(0);
  });

  // A Keep made without a known instance id; a later "deleted" from another database id makes the run adopt that id.
  async function keepWithoutInstance() {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    await offline.keepCopy(getPrompts().asks[0]);
    expect([...mem.decisions.values()].map((d) => d.server_instance_id)).toEqual([null]);
  }
  const otherDb: TripStatusResult = { kind: 'deleted', serverInstanceId: 'restored-db-9', deletedAt: DELETED_AT };

  it('control: with nothing changed meanwhile, the run adopts the observed instance id into the Keep', async () => {
    await keepWithoutInstance();
    await offline.reconcileOfflineCopies([], async () => otherDb);
    expect([...mem.decisions.values()].map((d) => [d.trip_id, d.server_instance_id])).toEqual([[TRIP, 'restored-db-9']]);
  });

  it('a Keep deleted during the run (re-download) is not resurrected by adopting an instance id', async () => {
    await keepWithoutInstance();
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP); // up to date: the server served it, Keep cleared
    expect(mem.decisions.size).toBe(0);
    g.release(otherDb);
    await run;
    expect(mem.decisions.size).toBe(0);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('a Keep replaced during the run is not overwritten by adopting an instance id', async () => {
    await keepWithoutInstance();
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    const [d] = [...mem.decisions.values()];
    await offline.offlineStore.putDecision({ ...d, server_instance_id: 'chosen-meanwhile', decided_at: '2026-10-22T09:00:00.000Z' });
    g.release(otherDb);
    await run;
    expect([...mem.decisions.values()].map((x) => x.server_instance_id)).toEqual(['chosen-meanwhile']);
  });

  it('a copy re-downloaded with new content during the run is not asked about', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    const io = fakeIo('b', TRIP);
    io.now = () => new Date(NOW.getTime() + 60_000);
    await downloadPackage(offline.offlineStore, io, TRIP);
    g.release({ kind: 'not_found' });
    const res = await run;
    expect(res?.asks).toEqual([]);
    expect(getPrompts().asks).toEqual([]);
    expect(decisionAnnouncements()).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('a copy refreshed (unchanged content) during the run is not asked about', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    const io = fakeIo('a', TRIP);
    io.now = () => new Date(NOW.getTime() + 60_000);
    expect((await downloadPackage(offline.offlineStore, io, TRIP)).status).toBe('up_to_date');
    g.release({ kind: 'not_found' });
    const res = await run;
    expect(res?.asks).toEqual([]);
    expect(getPrompts().asks).toEqual([]);
    expect(decisionAnnouncements()).toEqual([]);
  });

  it('control: a copy left alone during the run is still asked about', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    const g = gate();
    const run = offline.reconcileOfflineCopies([], g.statusOf);
    await g.called;
    g.release({ kind: 'not_found' });
    expect((await run)?.asks.map((a) => a.tripId)).toEqual([TRIP]);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
  });
});

describe('Decide later is session-only', () => {
  const ask = (): Ask => ({
    tripId: TRIP,
    serverKey: serverKeyOf(CUR),
    reason: 'not_found',
    title: 'Synthetic trip',
    startDate: null,
    endDate: null,
    host: 'api.synthetic.invalid',
    copyHost: 'api.synthetic.invalid',
    observedInstance: null,
  });

  it('hidden for the rest of the session (also when the failure reason changes), stores nothing', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    decideLater(getPrompts().asks[0]);
    for (const s of [{ kind: 'unreachable' }, { kind: 'error' }, { kind: 'unauthorized' }] as TripStatusResult[]) {
      await offline.reconcileOfflineCopies([], async () => s);
      expect(getPrompts().asks).toEqual([]);
    }
    expect(mem.decisions.size).toBe(0);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('a fresh app session (new module instance) asks again', () => {
    decideLater(ask());
    publishOutcome({ asks: [ask()], removed: [], resolved: [] });
    expect(getPrompts().asks).toEqual([]);
    jest.isolateModules(() => {
      const fresh = jest.requireActual<typeof import('../offline/prompts')>('../offline/prompts');
      fresh.publishOutcome({ asks: [ask()], removed: [], resolved: [] });
      expect(fresh.getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    });
  });

  it('decide later on one server key does not hide the question for another', () => {
    decideLater(ask());
    publishOutcome({ asks: [{ ...ask(), serverKey: serverKeyOf({ ...CUR, ownerId: 'owner-2' }) }], removed: [], resolved: [] });
    expect(getPrompts().asks).toHaveLength(1);
  });
});

// --- 5. screen reader labels ----------------------------------------------------------------------------------
describe('accessible labels name the trip', () => {
  // A screen inside the real Stack: the prompts register for announcements on navigation focus.
  const renderPrompts = () => renderRouter({ _layout: () => <Stack />, index: () => <OfflineCopyPrompts /> }, { initialUrl: '/' });
  const askWith = (title: string | null): Ask => ({
    tripId: TRIP,
    serverKey: serverKeyOf(CUR),
    reason: 'unreachable',
    title,
    startDate: '2026-10-21',
    endDate: '2026-10-27',
    host: 'api.synthetic.invalid',
    copyHost: 'api.synthetic.invalid',
    observedInstance: null,
  });

  it.each(['Zion & Bryce "loop" <2026>', 'Ruta del Sol — día 3 🏜️', 'x'.repeat(300)])('title %#', (title) => {
    publishOutcome({ asks: [askWith(title)], removed: [], resolved: [] });
    renderPrompts();
    for (const name of [`Keep ${title} on this device`, `Remove ${title} from this device`, `Decide later about ${title}`]) {
      expect(screen.getByRole('button', { name }).props.accessibilityLabel).toBe(name);
    }
    expect(screen.getByText(`Keep ${title} on this device?`)).toBeTruthy();
    expect(screen.queryByText(/was deleted/)).toBeNull();
  });

  it('an unreadable copy (no title) still gets distinct, descriptive labels', () => {
    publishOutcome({ asks: [askWith(null)], removed: [], resolved: [] });
    renderPrompts();
    const t = 'Offline copy that cannot be read on this device';
    expect(screen.getByRole('button', { name: `Keep ${t} on this device` })).toBeTruthy();
    expect(screen.getByRole('button', { name: `Remove ${t} from this device` })).toBeTruthy();
    expect(screen.getByRole('button', { name: `Decide later about ${t}` })).toBeTruthy();
    expect(screen.getByText('2026-10-21 → 2026-10-27')).toBeTruthy();
  });
});

// --- 6. TripListScreen: refreshing never deletes without confirmation -----------------------------------------
describe('TripListScreen pull-to-refresh with an empty list', () => {
  const LISTED: Trip = {
    id: '00000000-0000-4000-8000-0000000000e5',
    title: 'Synthetic listed trip',
    start_date: '2000-01-01',
    end_date: '2000-01-02',
    published_version_id: null,
    imported_version_id: null,
    open_draft_ids: [],
  };
  let statusReply: (id: string) => unknown;
  let serverTrips: Trip[];

  beforeEach(() => {
    serverTrips = [];
    statusReply = () => notFound();
    mockFetch.mockImplementation(async (url: string, init?: { method?: string }) => {
      const { pathname } = new URL(String(url));
      if ((init?.method ?? 'GET') !== 'GET') return new Promise(() => {});
      if (pathname === '/v1/trips') return reply([...serverTrips]);
      const m = /^\/v1\/trips\/([^/]+)\/status$/.exec(pathname);
      if (m) return statusReply(decodeURIComponent(m[1]));
      return new Promise(() => {});
    });
    jest.spyOn(AccessibilityInfo, 'announceForAccessibility');
  });

  const settle = async () => {
    for (let i = 0; i < 8; i++) await act(async () => {});
  };
  async function openList() {
    renderRouter({ _layout: () => <Stack />, index: TripListScreen, other: () => <Text>Other stub</Text> }, { initialUrl: '/' });
    jest.setSystemTime(NOW);
    await settle();
  }
  async function pull() {
    await act(async () => {
      await screen.UNSAFE_getByType(RefreshControl).props.onRefresh();
    });
    await settle();
  }

  it('repeated pulls across every non-confirming answer never call any store delete', async () => {
    await act(async () => void (await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP)));
    await act(async () => void (await downloadPackage(offline.offlineStore, fakeIo('a', OTHER), OTHER)));
    const spies = [
      jest.spyOn(mem, 'deleteTrip'),
      jest.spyOn(mem, 'deleteAll'),
      jest.spyOn(mem, 'deletePackage'),
      jest.spyOn(mem, 'deleteOrphans'),
    ];
    const partsBefore = [...mem.parts.keys()].sort();
    await openList();
    await waitFor(() => expect(getPrompts().asks).toHaveLength(2));
    const answers: ((id: string) => unknown)[] = [
      () => notFound(),
      () => reply(null, 503),
      () => Promise.reject(new TypeError('Network request failed')),
      (id) => reply({ trip_id: id, state: 'DELETED', deleted_at: '2026-10-20T00:00:00Z', server_instance_id: INSTANCE }),
      (id) => reply({ trip_id: id, state: 'deleted', deleted_at: '2026-10-20T00:00:00Z', server_instance_id: 'another-db' }),
      (id) => reply({ trip_id: id.toUpperCase(), state: 'deleted', deleted_at: '2026-10-20T00:00:00Z', server_instance_id: INSTANCE }),
      () => ({ ok: true, status: 200, json: async () => Promise.reject(new SyntaxError('<html>')) }),
    ];
    const statusCalls = () => mockFetch.mock.calls.filter(([u]) => /\/status$/.test(new URL(String(u)).pathname)).length;
    for (const a of answers) {
      statusReply = a;
      const before = statusCalls();
      await pull();
      expect(statusCalls() - before).toBe(2); // both copies were really checked on this pull
    }
    for (const s of spies) expect(s).not.toHaveBeenCalled();
    expect([...mem.parts.keys()].sort()).toEqual(partsBefore);
    expect(await copyIds()).toEqual([TRIP, OTHER].sort());
    expect(screen.getByText('Saved on this device')).toBeTruthy();
    expect(screen.queryByText(/was deleted on the server/)).toBeNull();
  });

  it('a list that omits the copy but answers "active" for it: no question, no delete', async () => {
    serverTrips = [LISTED];
    await act(async () => void (await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP)));
    const del = jest.spyOn(mem, 'deleteTrip');
    statusReply = (id) => reply({ trip_id: id, state: 'active', deleted_at: null, server_instance_id: INSTANCE });
    await openList();
    await pull();
    expect(del).not.toHaveBeenCalled();
    expect(getPrompts().asks).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);
  });
});
