/**
 * WP-OFFLINE (mobile): an offline copy is removed automatically ONLY on a confirmed "deleted" status for that trip
 * from the same server identity it was downloaded from. Everything else keeps the copy and asks, and a "keep"
 * decision stands until the server state changes. Synthetic data only.
 */
import type { TripStatusResult } from '../../api/client';
import { clearAllSnapshots, loadSnapshot, saveSnapshot } from '../../storage/cache';
import { trip as fixtureTrip, version as fixtureVersion } from '../../test-utils/fixtures';
import { INSTANCE, NOW, OTHER, TRIP, fakeIo } from '../../test-utils/offline';
import { resetTestAccess, setTestAccess, testBinding } from '../../test-utils/session';
import { destroyKey, open } from '../crypto';
import { keepCopy, offlineStore, reconcileOfflineCopies, removeAllOfflineData, removeCopyAfterAsk, removeTripOffline } from '../index';
import type { memoryStore } from '../memoryStore';
import { currentServer, downloadPackage, listCopies, readableCopies, sweep, type ServerIdentity } from '../package';
import { getPrompts, resetPrompts } from '../prompts';
import { applyReconcile, planReconcile, serverKeyOf, type CopyForPlan, type ReconcileAction, type StatusOf } from '../reconcile';
import type { KeepDecision } from '../types';

const mem = offlineStore as ReturnType<typeof memoryStore>;
const CUR: ServerIdentity = { apiBaseUrl: 'https://api.synthetic.invalid', ownerId: 'owner-1' };
const KEY = serverKeyOf(CUR);
const DELETED_AT = '2000-01-03T00:00:00+00:00';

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
const answer = (r: TripStatusResult): StatusOf => async () => r;
const deleted = (instance = 'I1'): StatusOf => answer({ kind: 'deleted', serverInstanceId: instance, deletedAt: DELETED_AT });
const decision = (over: Partial<KeepDecision> = {}): KeepDecision => ({
  trip_id: 'T1',
  server_key: KEY,
  server_instance_id: null,
  decided_at: '2000-01-01T00:00:00Z',
  ...over,
});
const plan = (over: Partial<Parameters<typeof planReconcile>[0]> = {}) =>
  planReconcile({ copies: [copy()], listedIds: [], current: CUR, statusOf: deleted(), decisions: [], ...over });
const types = (as: ReconcileAction[]) => as.map((a) => a.type);
const askOf = (as: ReconcileAction[]) => {
  const a = as[0];
  if (a.type !== 'ask') throw new Error(`expected ask, got ${a.type}`);
  return a;
};

const copyIds = async () => (await listCopies(offlineStore)).map((c) => c.tripId).sort();
const snapshotFor = (id: string) => ({
  trip: { ...fixtureTrip, id },
  version: fixtureVersion,
  bookings: fixtureTrip.bookings,
  savedAt: NOW.toISOString(),
});

beforeEach(async () => {
  await removeAllOfflineData();
  await clearAllSnapshots();
  resetPrompts();
});
afterEach(async () => {
  await destroyKey(TRIP);
  await destroyKey(OTHER);
});

// --- the pure planner --------------------------------------------------------------------------------------------
describe('planReconcile', () => {
  it('(a) removes only on a confirmed deletion from the same URL, owner and server instance', async () => {
    expect(await plan()).toEqual([{ type: 'remove_confirmed', tripId: 'T1', title: 'Synthetic trip', deletedAt: DELETED_AT }]);
  });

  it('(b) a trip missing from the list without confirmation is kept and asked about', async () => {
    const a = askOf(await plan({ statusOf: answer({ kind: 'not_found' }) }));
    expect(a.ask).toMatchObject({ tripId: 'T1', reason: 'not_found', title: 'Synthetic trip', startDate: '2000-01-01', endDate: '2000-01-02', host: 'api.synthetic.invalid' });
    expect(a.clearDecision).toBe(false);
  });

  it('(c) an empty list removes nothing: every copy is checked, and only asked about', async () => {
    const copies = [copy(), copy({ tripId: 'T2' }), copy({ tripId: 'T3', serverInstanceId: null })];
    const statuses: Record<string, TripStatusResult> = {
      T1: { kind: 'not_found' },
      T2: { kind: 'unreachable' },
      T3: { kind: 'deleted', serverInstanceId: 'I1', deletedAt: DELETED_AT },
    };
    const actions = await plan({ copies, listedIds: [], statusOf: async (id) => statuses[id] });
    expect(types(actions)).toEqual(['ask', 'ask', 'ask']);
  });

  // `asksServer`: a copy recorded as saved from another URL or owner is never looked up on this server (L4).
  it.each([
    ['another API URL', { apiBaseUrl: 'https://other.synthetic.invalid' }, 'deleted', 'different_server', false],
    ['another owner', { ownerId: 'owner-2' }, 'deleted', 'different_server', false],
    ['another server instance (reset database)', { serverInstanceId: 'I0' }, 'deleted', 'server_replaced', true],
    ['legacy copy: URL unknown', { apiBaseUrl: null }, 'deleted', 'unknown_server', true],
    ['legacy copy: owner unknown', { ownerId: null }, 'deleted', 'unknown_server', true],
    ['copy from an older server: instance unknown', { serverInstanceId: null }, 'deleted', 'unknown_server', true],
    ['legacy copy: everything unknown', { apiBaseUrl: null, ownerId: null, serverInstanceId: null }, 'deleted', 'unknown_server', true],
    ['another API URL, 404', { apiBaseUrl: 'https://other.synthetic.invalid' }, 'not_found', 'different_server', false],
  ] as const)('(d) %s: nothing removed even if the status says deleted; asks', async (_n, over, kind, reason, asksServer) => {
    const statusOf = jest.fn(kind === 'deleted' ? deleted('I1') : answer({ kind: 'not_found' }));
    const a = askOf(await plan({ copies: [copy(over)], statusOf }));
    expect(a.ask.reason).toBe(reason);
    expect(statusOf).toHaveBeenCalledTimes(asksServer ? 1 : 0);
    expect(a.ask.observedInstance).toBe(asksServer && kind === 'deleted' ? 'I1' : null);
    expect(a.ask.reportedDeleted).toBe(asksServer && kind === 'deleted');
  });

  it.each([
    ['network error / timeout', { kind: 'unreachable' } as TripStatusResult, 'unreachable'],
    ['401 / 403', { kind: 'unauthorized' } as TripStatusResult, 'unauthorized'],
    ['5xx / malformed / wrong trip id', { kind: 'error' } as TripStatusResult, 'server_error'],
    ['(f) 404 without tombstone', { kind: 'not_found' } as TripStatusResult, 'not_found'],
  ])('(e) %s: kept and asked (%#)', async (_n, status, reason) => {
    const a = askOf(await plan({ statusOf: answer(status) }));
    expect(a.ask.reason).toBe(reason);
  });

  it('(e) a statusOf that throws is unknown, never deletion', async () => {
    const a = askOf(await plan({ statusOf: async () => Promise.reject(new Error('boom')) }));
    expect(a.ask.reason).toBe('server_error');
  });

  it('status "active" (partial list) keeps silently and does not ask', async () => {
    expect(await plan({ statusOf: answer({ kind: 'active', serverInstanceId: 'I1' }) })).toEqual([{ type: 'keep', tripId: 'T1', why: 'on_server' }]);
  });

  it('listed trips are kept without a status request', async () => {
    const statusOf = jest.fn(deleted());
    expect(await plan({ listedIds: ['T1'], statusOf })).toEqual([{ type: 'keep', tripId: 'T1', why: 'on_server' }]);
    expect(statusOf).not.toHaveBeenCalled();
  });

  it('(g) a standing keep decision suppresses the question, also when the failure reason flips', async () => {
    for (const s of [{ kind: 'not_found' }, { kind: 'unreachable' }, { kind: 'error' }, { kind: 'unauthorized' }] as TripStatusResult[]) {
      expect(await plan({ statusOf: answer(s), decisions: [decision()] })).toEqual([{ type: 'keep', tripId: 'T1', why: 'kept_by_user' }]);
    }
  });

  it('(g) a keep decision made against another server key does not apply', async () => {
    const other = decision({ server_key: serverKeyOf({ ...CUR, ownerId: 'owner-2' }) });
    expect(types(await plan({ statusOf: answer({ kind: 'not_found' }), decisions: [other] }))).toEqual(['ask']);
  });

  it('(g) a different, known server instance than at decision time clears the decision and asks again', async () => {
    const a = askOf(await plan({ copies: [copy({ serverInstanceId: null })], statusOf: deleted('I2'), decisions: [decision({ server_instance_id: 'I1' })] }));
    expect(a.clearDecision).toBe(true);
    expect(a.ask.observedInstance).toBe('I2');
  });

  it('(g) the same instance as at decision time keeps the decision', async () => {
    const actions = await plan({ copies: [copy({ serverInstanceId: null })], statusOf: deleted('I1'), decisions: [decision({ server_instance_id: 'I1' })] });
    expect(actions).toEqual([{ type: 'keep', tripId: 'T1', why: 'kept_by_user' }]);
  });

  it('(g) a decision made without an instance id adopts the first one observed', async () => {
    const actions = await plan({ copies: [copy({ serverInstanceId: null })], statusOf: deleted('I1'), decisions: [decision()] });
    expect(actions).toEqual([{ type: 'keep', tripId: 'T1', why: 'kept_by_user', adoptInstance: { serverKey: KEY, instanceId: 'I1' } }]);
  });

  // Product policy (owner decision; raised as an open question, deliberately NOT changed by the review fixes): a
  // standing "Keep on this device" does not protect a copy from a confirmed deletion by the same server identity.
  it('policy: a confirmed same-identity "deleted" removes the copy even though the user chose Keep', async () => {
    for (const inst of [null, 'I1', 'I-other']) {
      expect(await plan({ statusOf: deleted('I1'), decisions: [decision({ server_instance_id: inst })] })).toEqual([
        { type: 'remove_confirmed', tripId: 'T1', title: 'Synthetic trip', deletedAt: DELETED_AT },
      ]);
    }
  });

  it('(g) seeing the trip listed or active clears a keep decision', async () => {
    expect(await plan({ listedIds: ['T1'], decisions: [decision()] })).toEqual([{ type: 'clear_decision', tripId: 'T1', serverKey: KEY }]);
    expect(await plan({ statusOf: answer({ kind: 'active', serverInstanceId: 'I1' }), decisions: [decision()] })).toEqual([
      { type: 'clear_decision', tripId: 'T1', serverKey: KEY },
    ]);
  });
});

// --- (i) no path deletes from a list alone ----------------------------------------------------------------------
describe('no deletion from list data', () => {
  it('sweep takes no server list (arity and type)', async () => {
    expect(sweep.length).toBe(2);
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await downloadPackage(offlineStore, fakeIo('a', OTHER), OTHER);
    // @ts-expect-error -- the list parameter no longer exists; even if passed at runtime it is ignored
    expect(await sweep(offlineStore, NOW, [OTHER])).toEqual([]);
    expect(await sweep(offlineStore, NOW)).toEqual([]);
    expect(await copyIds()).toEqual([TRIP, OTHER].sort());
  });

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
  const pick = <T,>(rnd: () => number, xs: readonly T[]) => xs[Math.floor(rnd() * xs.length)];

  /** Any answer except a "deleted" that matches the copy's full identity. */
  function nonConfirming(rnd: () => number, c: CopyForPlan): TripStatusResult {
    const kind = pick(rnd, ['active', 'not_found', 'unreachable', 'unauthorized', 'error', 'deleted'] as const);
    if (kind === 'active') return { kind, serverInstanceId: pick(rnd, ['I1', 'I2']) };
    if (kind !== 'deleted') return { kind };
    const known = c.apiBaseUrl === CUR.apiBaseUrl && c.ownerId === CUR.ownerId && c.serverInstanceId !== null;
    const instance = known ? (c.serverInstanceId === 'I1' ? 'I2' : 'I1') : pick(rnd, ['I1', 'I2']);
    return { kind, serverInstanceId: instance, deletedAt: DELETED_AT };
  }

  function randomCopies(rnd: () => number): CopyForPlan[] {
    const n = 1 + Math.floor(rnd() * 6);
    return Array.from({ length: n }, (_, i) =>
      copy({
        tripId: `T${i}`,
        apiBaseUrl: pick(rnd, [CUR.apiBaseUrl, 'https://other.synthetic.invalid', null]),
        ownerId: pick(rnd, [CUR.ownerId, 'owner-2', null]),
        serverInstanceId: pick(rnd, ['I1', 'I2', null]),
      }),
    );
  }

  it('property: 400 random lists (empty, partial, unrelated) with no matching "deleted" yield zero removals', async () => {
    for (let seed = 1; seed <= 400; seed++) {
      const rnd = mulberry32(seed);
      const copies = randomCopies(rnd);
      const listed = copies.filter(() => rnd() < 0.3).map((c) => c.tripId).concat(rnd() < 0.5 ? ['unrelated'] : []);
      const answers = new Map(copies.map((c) => [c.tripId, nonConfirming(rnd, c)]));
      const decisions = copies.filter(() => rnd() < 0.3).map((c) => decision({ trip_id: c.tripId, server_instance_id: pick(rnd, ['I1', 'I2', null]) }));
      const actions = await planReconcile({ copies, listedIds: listed, current: CUR, statusOf: async (id) => answers.get(id)!, decisions });
      expect({ seed, removals: actions.filter((a) => a.type === 'remove_confirmed') }).toEqual({ seed, removals: [] });
      expect(actions).toHaveLength(copies.length);
    }
  });

  it('property: through the real store, random lists and non-confirming answers never delete a copy', async () => {
    for (let seed = 1; seed <= 25; seed++) {
      // An "unauthorized" answer now locks the session (WP-OFFLINE-GAPS policy G); each round starts verified again.
      resetTestAccess();
      const rnd = mulberry32(seed);
      await downloadPackage(offlineStore, fakeIo('a', TRIP, { instance: pick(rnd, [INSTANCE, null]) }), TRIP);
      await downloadPackage(offlineStore, fakeIo('a', OTHER, { server: pick(rnd, [currentServer(), CUR]) }), OTHER);
      const before = mem.parts.size;
      const copies = readableCopies(await listCopies(offlineStore)); // copies saved for CUR are locked here
      const answers = new Map(copies.map((c) => [c.tripId, nonConfirming(rnd, c)]));
      const listed = pick(rnd, [[], [TRIP], [OTHER], ['unrelated']]);
      await reconcileOfflineCopies(listed, async (id) => {
        const a = answers.get(id) ?? ({ kind: 'not_found' } as TripStatusResult); // locked copies are never checked
        // the real identity of these copies is currentServer(); never answer a deletion it would accept
        return a.kind === 'deleted' ? { ...a, serverInstanceId: 'not-the-copy-instance' } : a;
      });
      expect({ seed, copies: await copyIds(), parts: mem.parts.size }).toEqual({ seed, copies: [TRIP, OTHER].sort(), parts: before });
      await removeAllOfflineData();
    }
  });
});

// --- through the real store and prompts -------------------------------------------------------------------------
describe('reconcileOfflineCopies with the device store', () => {
  const statusDeleted = (instance = INSTANCE): StatusOf => async () => ({ kind: 'deleted', serverInstanceId: instance, deletedAt: DELETED_AT });
  const status404: StatusOf = async () => ({ kind: 'not_found' });

  it('(a) a confirmed deletion removes the copy, its bookings part, its key, its decisions and the legacy snapshot, with a notice', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await downloadPackage(offlineStore, fakeIo('a', OTHER), OTHER);
    await saveSnapshot(snapshotFor(TRIP), NOW);
    await offlineStore.putDecision(decision({ trip_id: TRIP, server_key: 'elsewhere' }));
    const sealed = [...mem.parts.entries()].filter(([k]) => k.startsWith(`${TRIP}|`));
    expect(sealed.map(([k]) => k.split('|')[2]).sort()).toEqual(['bookings', 'itinerary', 'places']);

    const res = await reconcileOfflineCopies([OTHER], statusDeleted());
    expect(res?.removed).toEqual([{ tripId: TRIP, title: 'vegas-pilot-2026' }]);
    expect(await copyIds()).toEqual([OTHER]);
    expect([...mem.parts.keys()].some((k) => k.startsWith(`${TRIP}|`))).toBe(false); // bookings part included
    expect([...mem.decisions.values()].filter((d) => d.trip_id === TRIP)).toEqual([]);
    for (const [k, payload] of sealed) {
      const [, pkg, name] = k.split('|');
      await expect(open(TRIP, pkg, name, payload)).rejects.toThrow(); // key destroyed
    }
    expect(await loadSnapshot(TRIP, NOW)).toBeNull();
    expect(getPrompts().notices).toEqual([
      { tripId: TRIP, title: 'vegas-pilot-2026', message: 'Trip vegas-pilot-2026 was deleted on the server; removed from this device.' },
    ]);
    expect(getPrompts().asks).toEqual([]);
  });

  // WP-OFFLINE-GAPS (policies I and C): such copies are locked and excluded from reconciliation: kept, never
  // checked, never asked about (a question would show their title). Previously asked as unknown/different_server.
  it('(d) a copy saved before identities were recorded is never auto-removed, even on "deleted" (locked, not asked)', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    for (const r of mem.rows.values()) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    const statusOf = jest.fn(statusDeleted());
    await reconcileOfflineCopies([], statusOf);
    expect(await copyIds()).toEqual([TRIP]);
    expect(statusOf).not.toHaveBeenCalled();
    expect(getPrompts().asks).toEqual([]);
  });

  it('(d) a copy downloaded from another server URL is never auto-removed (locked, not asked)', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP, { server: { apiBaseUrl: 'https://old.synthetic.invalid', ownerId: currentServer().ownerId } }), TRIP);
    const statusOf = jest.fn(statusDeleted());
    await reconcileOfflineCopies([], statusOf);
    expect(await copyIds()).toEqual([TRIP]);
    expect(statusOf).not.toHaveBeenCalled();
    expect(getPrompts().asks).toEqual([]);
  });

  it('(g) Keep: no repeat question on later refreshes (reason flips too); asked again after the trip was seen and went missing again', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await reconcileOfflineCopies([], status404);
    expect(getPrompts().asks).toHaveLength(1);
    await keepCopy(getPrompts().asks[0]);
    expect(getPrompts().asks).toEqual([]);
    expect([...mem.decisions.values()]).toEqual([
      expect.objectContaining({ trip_id: TRIP, server_key: serverKeyOf(currentServer()), server_instance_id: null }),
    ]);

    await reconcileOfflineCopies([], async () => ({ kind: 'unreachable' }));
    await reconcileOfflineCopies([], status404);
    await reconcileOfflineCopies([], async () => ({ kind: 'error' }));
    expect(getPrompts().asks).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);

    await reconcileOfflineCopies([TRIP], status404); // seen on the server: decision cleared
    expect(mem.decisions.size).toBe(0);
    await reconcileOfflineCopies([], status404);
    expect(getPrompts().asks.map((a) => a.tripId)).toEqual([TRIP]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('(g) Keep, then a different server database answers: the decision is cleared and the question returns', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await reconcileOfflineCopies([], statusDeleted('reset-db-1')); // instance differs from the copy's: ask
    expect(getPrompts().asks[0]).toMatchObject({ reason: 'server_replaced', observedInstance: 'reset-db-1', reportedDeleted: true });
    await keepCopy(getPrompts().asks[0]);
    await reconcileOfflineCopies([], statusDeleted('reset-db-1'));
    expect(getPrompts().asks).toEqual([]);
    await reconcileOfflineCopies([], statusDeleted('reset-db-2'));
    expect(getPrompts().asks.map((a) => a.observedInstance)).toEqual(['reset-db-2']);
    expect(mem.decisions.size).toBe(0);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('policy (owner decision, open question): Keep, then a confirmed same-identity deletion => removed with a notice', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await reconcileOfflineCopies([], status404);
    await keepCopy(getPrompts().asks[0]);
    expect([...mem.decisions.values()].map((d) => d.trip_id)).toEqual([TRIP]);
    const res = await reconcileOfflineCopies([], statusDeleted());
    expect(res?.removed).toEqual([{ tripId: TRIP, title: 'vegas-pilot-2026' }]);
    expect(await copyIds()).toEqual([]);
    expect(mem.parts.size).toBe(0);
    expect(mem.decisions.size).toBe(0);
    expect(getPrompts().notices.map((n) => n.tripId)).toEqual([TRIP]);
  });

  it('(h) Remove: the copy and its bookings are gone and the decision is cleared', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await saveSnapshot(snapshotFor(TRIP), NOW);
    await reconcileOfflineCopies([], status404);
    await keepCopy(getPrompts().asks[0]);
    expect(mem.decisions.size).toBe(1);
    await removeCopyAfterAsk(TRIP);
    expect(await copyIds()).toEqual([]);
    expect(mem.parts.size).toBe(0);
    expect(mem.decisions.size).toBe(0);
    expect(await loadSnapshot(TRIP, NOW)).toBeNull();
    expect(getPrompts().asks).toEqual([]);
  });

  it('an overlapping, older run does not overwrite the newer run’s questions', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    let release!: () => void;
    const slow = reconcileOfflineCopies([], () => new Promise((r) => (release = () => r({ kind: 'unreachable' }))));
    await new Promise((r) => setImmediate(r));
    await reconcileOfflineCopies([TRIP], status404); // newer: trip listed, no question
    release();
    await slow;
    expect(getPrompts().asks).toEqual([]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('a removal that cannot run (download in progress) keeps the copy and reports it as failed', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    const io = fakeIo('b', TRIP);
    let res: Awaited<ReturnType<typeof reconcileOfflineCopies>> | undefined;
    io.onPart = async () => {
      res ??= await reconcileOfflineCopies([], statusDeleted());
    };
    await downloadPackage(offlineStore, io, TRIP);
    expect(res?.failed).toEqual([TRIP]);
    expect(await copyIds()).toEqual([TRIP]);
  });
});

// --- applier ---------------------------------------------------------------------------------------------------
describe('applyReconcile', () => {
  const deps = () => ({
    removeCopy: jest.fn(async () => true),
    clearLegacy: jest.fn(async () => undefined),
    clearDecision: jest.fn(async () => undefined),
    saveDecision: jest.fn(async () => undefined),
    now: () => NOW,
  });

  it('with only ["remove_confirmed"], changes nothing else', async () => {
    const d = deps();
    const ask = askOf(await plan({ statusOf: deleted('I9'), decisions: [decision({ server_instance_id: 'I1' })] }));
    const actions: ReconcileAction[] = [
      ask,
      { type: 'clear_decision', tripId: 'T2', serverKey: KEY },
      { type: 'keep', tripId: 'T3', why: 'kept_by_user', adoptInstance: { serverKey: KEY, instanceId: 'I1' } },
      { type: 'remove_confirmed', tripId: 'T4', title: 't', deletedAt: DELETED_AT },
    ];
    const res = await applyReconcile(actions, d, ['remove_confirmed']);
    expect(d.clearDecision).not.toHaveBeenCalled();
    expect(d.saveDecision).not.toHaveBeenCalled();
    expect(d.removeCopy).toHaveBeenCalledTimes(1);
    expect(d.removeCopy).toHaveBeenCalledWith('T4');
    expect(d.clearLegacy).toHaveBeenCalledWith('T4');
    expect(res.asks).toHaveLength(1);
  });

  it('clears the legacy snapshot even if removing the copy fails, and reports the failure', async () => {
    const d = deps();
    d.removeCopy.mockRejectedValueOnce(new Error('busy'));
    const res = await applyReconcile([{ type: 'remove_confirmed', tripId: 'T4', title: 't', deletedAt: DELETED_AT }], d);
    expect(d.clearLegacy).toHaveBeenCalledWith('T4');
    expect(res).toMatchObject({ removed: [], failed: ['T4'] });
  });
});

// --- identity on stored copies and the decision store -----------------------------------------------------------
describe('server identity and keep decisions on the device', () => {
  it('activation records the API base URL (normalised), owner and manifest instance id', async () => {
    // The session must be verified as that identity for the copy to be readable (WP-OFFLINE-GAPS).
    setTestAccess('verified', testBinding({ api_base_url: CUR.apiBaseUrl, owner_id: CUR.ownerId }), CUR.apiBaseUrl);
    await downloadPackage(offlineStore, fakeIo('a', TRIP, { server: { apiBaseUrl: 'https://api.synthetic.invalid//', ownerId: 'owner-1' } }), TRIP);
    expect((await listCopies(offlineStore))[0]).toMatchObject({
      tripId: TRIP,
      title: 'vegas-pilot-2026',
      startDate: '2026-10-21',
      endDate: '2026-10-27',
      apiBaseUrl: 'https://api.synthetic.invalid',
      ownerId: 'owner-1',
      serverInstanceId: INSTANCE,
    });
  });

  // WP-OFFLINE-GAPS: the instance recorded is the one GET /v1/session verified (previously: the manifest's, or NULL).
  it.each([null, '', 42])('a manifest without a usable instance id (%p) records the verified session instance', async (instance) => {
    const io = fakeIo('a', TRIP);
    io.current.manifest.server_instance_id = instance as string | null;
    await downloadPackage(offlineStore, io, TRIP);
    expect((await listCopies(offlineStore))[0]).toMatchObject({ kind: 'readable', serverInstanceId: INSTANCE });
  });

  // WP-OFFLINE-GAPS policy I replaces the former instance backfill (two tests): a copy with any unknown identity
  // field is never adopted by the current account, from the same or another URL/owner; the refresh is refused
  // (LOCKED) without reading or changing the copy.
  it('a copy with an unknown instance id is never adopted by a refresh (no backfill; LOCKED, copy unchanged)', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    for (const r of mem.rows.values()) Object.assign(r, { server_instance_id: null });
    const before = JSON.stringify([...mem.rows.values()]);
    for (const server of [undefined, { ...currentServer(), apiBaseUrl: 'https://other.synthetic.invalid' }, { ...currentServer(), ownerId: 'owner-2' }]) {
      await expect(downloadPackage(offlineStore, fakeIo('a', TRIP, { server }), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    }
    expect(JSON.stringify([...mem.rows.values()])).toBe(before);
    expect((await listCopies(offlineStore)).map((c) => c.kind)).toEqual(['locked']);
  });

  it('re-downloading (new content or up to date) clears keep decisions', async () => {
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await offlineStore.putDecision(decision({ trip_id: TRIP }));
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP); // up to date
    expect(mem.decisions.size).toBe(0);
    await offlineStore.putDecision(decision({ trip_id: TRIP }));
    await downloadPackage(offlineStore, fakeIo('b', TRIP), TRIP); // activated
    expect(mem.decisions.size).toBe(0);
  });

  it('a decision is never stored without a copy, and goes with the copy or with every copy', async () => {
    await offlineStore.putDecision(decision({ trip_id: TRIP }));
    expect(mem.decisions.size).toBe(0);
    await downloadPackage(offlineStore, fakeIo('a', TRIP), TRIP);
    await downloadPackage(offlineStore, fakeIo('a', OTHER), OTHER);
    await offlineStore.putDecision(decision({ trip_id: TRIP }));
    await offlineStore.putDecision(decision({ trip_id: OTHER }));
    await removeTripOffline(TRIP);
    expect([...mem.decisions.values()].map((d) => d.trip_id)).toEqual([OTHER]);
    await removeAllOfflineData();
    expect(mem.decisions.size).toBe(0);
  });
});
