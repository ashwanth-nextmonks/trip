// GET /v1/trips/{id}/status from the app: strict parsing, a bounded wait, and every failure reported as "could not
// find out" (never as "deleted"). Then, end to end through the real client: none of those failures removes a copy.
// Synthetic data only.
import { STATUS_TIMEOUT_MS, getTripStatus, parseTripStatus } from '../api/client';
import { offlineStore, reconcileOfflineCopies, removeAllOfflineData } from '../offline';
import { destroyKey } from '../offline/crypto';
import { getAccessContext } from '../auth/session';
import { downloadPackage, listCopies } from '../offline/package';
import { getPrompts, resetPrompts } from '../offline/prompts';
import { INSTANCE, TRIP, fakeIo } from '../test-utils/offline';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const notFound = () => reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404);
const active = { trip_id: TRIP, state: 'active', deleted_at: null, server_instance_id: INSTANCE };
const deleted = { trip_id: TRIP, state: 'deleted', deleted_at: '2026-10-20T10:00:00+00:00', server_instance_id: INSTANCE };

beforeEach(async () => {
  mockFetch.mockReset();
  resetPrompts();
  await removeAllOfflineData();
});
afterEach(async () => {
  jest.useRealTimers();
  await destroyKey(TRIP);
});

describe('parseTripStatus (strict)', () => {
  it('accepts exactly the two documented answers', () => {
    expect(parseTripStatus(active, TRIP)).toEqual({ kind: 'active', serverInstanceId: INSTANCE });
    expect(parseTripStatus(deleted, TRIP)).toEqual({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: deleted.deleted_at });
  });

  it.each([
    ['null', null],
    ['an array', [deleted]],
    ['{}', {}],
    ['another trip id', { ...deleted, trip_id: 'someone-else' }],
    ['no trip id', { ...deleted, trip_id: undefined }],
    ['unknown state', { ...deleted, state: 'gone' }],
    ['deleted without deleted_at', { ...deleted, deleted_at: null }],
    ['deleted with an unparseable deleted_at', { ...deleted, deleted_at: 'yesterday' }],
    ['active with deleted_at', { ...active, deleted_at: deleted.deleted_at }],
    ['no instance id', { ...deleted, server_instance_id: undefined }],
    ['empty instance id', { ...deleted, server_instance_id: ' ' }],
    ['numeric instance id', { ...deleted, server_instance_id: 7 }],
  ])('rejects %s as an error', (_n, body) => {
    expect(parseTripStatus(body, TRIP)).toEqual({ kind: 'error' });
  });
});

describe('getTripStatus', () => {
  it('requests the trip status path (encoded) with an abort signal', async () => {
    mockFetch.mockResolvedValue(reply({ ...active, trip_id: 'a/b' }));
    expect(await getTripStatus('a/b')).toEqual({ kind: 'active', serverInstanceId: INSTANCE });
    const [url, init] = mockFetch.mock.calls[0];
    expect(new URL(String(url)).pathname).toBe('/v1/trips/a%2Fb/status');
    expect(init.signal).toBeDefined();
    expect(init.method).toBe('GET');
  });

  it.each([
    ['404 TRIP_NOT_FOUND', () => notFound(), 'not_found'],
    ['a non-API 404 (proxy, captive portal)', () => reply({ detail: 'Not Found' }, 404), 'error'],
    ['401', () => reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401), 'unauthorized'],
    // Review M-403: only a 403 with an AUTH_REJECTION_CODES code is an auth rejection; a permission 403 is an error.
    ['403 FORBIDDEN (permission)', () => reply({ detail: { code: 'FORBIDDEN', message: 'x' } }, 403), 'error'],
    ['403 SESSION_REVOKED (auth rejection)', () => reply({ detail: { code: 'SESSION_REVOKED', message: 'x' } }, 403), 'unauthorized'],
    ['500', () => reply({ detail: { code: 'INTERNAL', message: 'x' } }, 500), 'error'],
    ['503', () => reply(null, 503), 'error'],
    ['malformed JSON', () => ({ ok: true, status: 200, json: async () => Promise.reject(new SyntaxError('Unexpected token')) }), 'error'],
    ['{}', () => reply({}), 'error'],
    ['wrong trip_id', () => reply({ ...deleted, trip_id: 'someone-else' }), 'error'],
  ])('%s -> %s', async (_n, res, kind) => {
    mockFetch.mockResolvedValue(res());
    expect(await getTripStatus(TRIP)).toEqual({ kind });
  });

  it('a network error is "unreachable"', async () => {
    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'unreachable' });
  });

  it('times out after STATUS_TIMEOUT_MS by aborting the request', async () => {
    jest.useFakeTimers();
    let aborted = false;
    mockFetch.mockImplementation(
      (_u: string, init: { signal: AbortSignal }) =>
        new Promise((_res, rej) =>
          init.signal.addEventListener('abort', () => {
            aborted = true;
            rej(Object.assign(new Error('Aborted'), { name: 'AbortError' }));
          }),
        ),
    );
    const p = getTripStatus(TRIP);
    await jest.advanceTimersByTimeAsync(STATUS_TIMEOUT_MS - 1);
    expect(aborted).toBe(false);
    await jest.advanceTimersByTimeAsync(1);
    expect(await p).toEqual({ kind: 'unreachable' });
    expect(aborted).toBe(true);
    expect(STATUS_TIMEOUT_MS).toBe(10_000);
  });

  it('clears its timeout timer after a successful answer (no stray abort later)', async () => {
    jest.useFakeTimers();
    mockFetch.mockResolvedValue(reply(active));
    expect(jest.getTimerCount()).toBe(0);
    expect(await getTripStatus(TRIP)).toEqual({ kind: 'active', serverInstanceId: INSTANCE });
    expect(jest.getTimerCount()).toBe(0);
  });

  it('still gives up when the platform ignores the abort', async () => {
    jest.useFakeTimers();
    mockFetch.mockImplementation(() => new Promise(() => {}));
    const p = getTripStatus(TRIP, 500);
    await jest.advanceTimersByTimeAsync(500);
    expect(await p).toEqual({ kind: 'unreachable' });
  });
});

describe('(e) end to end: no failure of the status check removes a copy', () => {
  const failures: [string, () => unknown][] = [
    ['network error', () => Promise.reject(new TypeError('Network request failed'))],
    ['500', () => reply({ detail: { code: 'INTERNAL', message: 'x' } }, 500)],
    ['503', () => reply(null, 503)],
    ['404 without tombstone', notFound],
    ['malformed JSON', () => ({ ok: true, status: 200, json: async () => Promise.reject(new SyntaxError('bad')) })],
    ['{}', () => reply({})],
    ['deleted, wrong trip_id', () => reply({ ...deleted, trip_id: 'someone-else' })],
    ['deleted, another server instance', () => reply({ ...deleted, server_instance_id: 'another-instance' })],
    ['403 FORBIDDEN (permission, not an auth rejection)', () => reply({ detail: { code: 'FORBIDDEN', message: 'x' } }, 403)],
  ];

  it.each(failures)('%s: kept and asked', async (_n, res) => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    mockFetch.mockImplementation(async () => res());
    await reconcileOfflineCopies([]);
    expect((await listCopies(offlineStore)).map((c) => c.tripId)).toEqual([TRIP]);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    expect(getPrompts().notices).toEqual([]);
  });

  // WP-OFFLINE-GAPS policy G: an authoritative 401 (or 403 with an AUTH_REJECTION_CODES code) locks the session (copy, bookings and key kept) instead of
  // asking about the copy; the question would name a trip the session may no longer show.
  it.each([
    ['401', () => reply({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }, 401)],
    ['403 SESSION_REVOKED', () => reply({ detail: { code: 'SESSION_REVOKED', message: 'x' } }, 403)],
  ])('%s: kept, session locked, not asked', async (_n, res) => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    mockFetch.mockImplementation(async () => res());
    await reconcileOfflineCopies([]);
    expect(getAccessContext().state).toBe('rejected');
    expect((await listCopies(offlineStore)).map((c) => [c.tripId, c.kind])).toEqual([[TRIP, 'locked']]);
    expect(getPrompts().asks).toEqual([]);
    expect(getPrompts().notices).toEqual([]);
  });

  it('timeout: kept and asked', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    jest.useFakeTimers();
    mockFetch.mockImplementation(() => new Promise(() => {}));
    const run = reconcileOfflineCopies([]);
    await jest.advanceTimersByTimeAsync(STATUS_TIMEOUT_MS);
    await run;
    expect((await listCopies(offlineStore)).map((c) => c.tripId)).toEqual([TRIP]);
    expect(getPrompts().asks.map((a) => [a.tripId, a.reason])).toEqual([[TRIP, 'unreachable']]);
  });

  it('positive control: a matching "deleted" removes the copy', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    mockFetch.mockImplementation(async () => reply(deleted));
    await reconcileOfflineCopies([]);
    expect(await listCopies(offlineStore)).toEqual([]);
    expect(getPrompts().notices.map((n) => n.tripId)).toEqual([TRIP]);
  });
});
