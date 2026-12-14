/**
 * Independent QA for WP-OFFLINE-GAPS: property-based check of the session state machine (src/auth/session.ts) and the
 * access policy (src/offline/access.ts). Random, seeded sequences of sign-in/out, account switches, expiry, network
 * modes, authoritative 401s and cold restarts are run against a fake server; after every step the invariants below
 * must hold. Deterministic (fixed seeds, no new dependency). Jest simulation only, not device evidence.
 *
 * Invariants:
 *  P1 A copy of owner X is readable  <=>  the last authoritative event was the server confirming X
 *     (events: server answered 200 for X, server answered 401/403, explicit sign-out, and (review H1) a sign-in
 *     started while X was readable whose next credential is not X's). Transport failures, 5xx, malformed answers,
 *     expiry, offline sign-in attempts as the same owner and cold restarts are not authoritative.
 *  P2 Within one app run the generation never decreases, and it increases whenever the readable set changes.
 *  P3 The persisted binding never holds a credential, and names only an owner the server confirmed.
 *  P4 A copy with any unknown identity field, or from another API URL / instance, is never readable.
 *  P5 (review M-rejected-autounlock) A background verify() never moves the session out of `rejected`; a 200 it
 *     receives then is not an authoritative unlock event for P1. Only signIn() lifts a rejection.
 */
import { ApiError, OfflineError } from '../api/client';
import type { AuthClient, KeyValueStore } from '../auth';
import { BINDING_KEY, createSession, type Session, type SessionDeps } from '../auth/session';
import { decideAccess } from '../offline/access';
import type { CopyIdentity } from '../offline/types';

const URL = 'https://api.synthetic.invalid';
const INSTANCE = 'inst-1';
const OWNERS = ['owner-a', 'owner-b'] as const;
const copyOf = (owner: string, over: Partial<CopyIdentity> = {}): CopyIdentity => ({ api_base_url: URL, owner_id: owner, server_instance_id: INSTANCE, ...over });

/** Small deterministic PRNG (mulberry32). */
function rng(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

type Mode = 'online' | 'offline' | 'reject' | 'flaky5xx' | 'malformed';
type Event = { kind: 'served'; owner: string } | { kind: 'unauthorized' } | { kind: 'signout' } | { kind: 'switch' } | { kind: 'start' };

function world() {
  const map = new Map<string, string>();
  const store: KeyValueStore = { get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
  const auth = { user: 'owner-a' as string | null, pending: null as string | null };
  const client: AuthClient = {
    kind: 'dev',
    headers: async (): Promise<Record<string, string>> => (auth.user ? { 'X-Dev-User': auth.user } : {}),
    peekNextHeaders: () => ({ 'X-Dev-User': auth.pending ?? auth.user ?? 'owner-a' }),
    signIn: async () => {
      auth.user = auth.pending ?? auth.user ?? 'owner-a';
      auth.pending = null;
    },
    signOut: async () => {
      auth.user = null;
      auth.pending = null;
    },
    onUnauthorized: async () => undefined,
  };
  const w = { map, auth, mode: 'online' as Mode, last: { kind: 'start' } as Event, served: new Set<string>() };
  const deps: SessionDeps = {
    apiBaseUrl: `${URL}/`,
    store,
    authClient: () => client,
    fetchIdentity: async () => {
      switch (w.mode) {
        case 'offline':
          throw new OfflineError('Network request failed');
        case 'flaky5xx':
          throw new ApiError(503, 'HTTP_ERROR', 'x');
        case 'malformed':
          return { owner_id: auth.user ?? 'x' }; // no instance: unusable
        case 'reject':
          w.last = { kind: 'unauthorized' };
          throw new ApiError(401, 'UNAUTHENTICATED', 'x');
        default:
          if (!auth.user) {
            w.last = { kind: 'unauthorized' };
            throw new ApiError(401, 'UNAUTHENTICATED', 'x');
          }
          w.last = { kind: 'served', owner: auth.user };
          w.served.add(auth.user);
          return { owner_id: auth.user, server_instance_id: INSTANCE, auth_mode: 'dev' };
      }
    },
    now: () => new Date('2026-10-22T08:00:00Z'),
    timeoutMs: 1_000,
  };
  return { w, deps };
}

const FOREIGN: Partial<CopyIdentity>[] = [{ owner_id: null }, { server_instance_id: null }, { api_base_url: null }, { api_base_url: `${URL}.evil` }, { server_instance_id: 'inst-2' }];

const readableOwners = (s: Session) => OWNERS.filter((o) => decideAccess(copyOf(o), s.getAccessContext()).allowed);

const OPS = ['online', 'offline', 'reject', 'flaky5xx', 'malformed', 'signInA', 'signInB', 'signIn', 'signOut', 'verify', 'markExpired', 'restart'] as const;
type Op = (typeof OPS)[number];

async function runSequence(seed: number, length: number): Promise<Op[]> {
  const rand = rng(seed);
  const { w, deps } = world();
  let s = createSession(deps);
  await s.boot();
  const trace: Op[] = [];
  const fail = (what: string) => {
    throw new Error(`${what} (seed ${seed}; ops ${trace.join(' > ')})`);
  };
  const check = (prevGen: number, prevReadable: readonly string[], sameRun: boolean) => {
    const ctx = s.getAccessContext();
    const readable = readableOwners(s);
    // P1
    const expected = w.last.kind === 'served' ? [w.last.owner] : [];
    if (JSON.stringify(readable) !== JSON.stringify(expected)) fail(`P1: readable ${JSON.stringify(readable)}, expected ${JSON.stringify(expected)} after ${w.last.kind}`);
    // P2
    if (sameRun) {
      if (ctx.generation < prevGen) fail('P2: generation decreased');
      if (JSON.stringify(readable) !== JSON.stringify(prevReadable) && ctx.generation <= prevGen) fail('P2: readable set changed without a new generation');
    }
    // P3
    const raw = w.map.get(BINDING_KEY);
    if (raw && /Bearer|token|X-Dev-User/i.test(raw)) fail('P3: credential in the binding');
    if (raw && !w.served.has(JSON.parse(raw).owner_id)) fail('P3: binding names an owner the server never confirmed');
    // P4
    for (const o of OWNERS) {
      for (const over of FOREIGN) if (decideAccess(copyOf(o, over), ctx).allowed) fail(`P4: foreign/unknown copy readable ${JSON.stringify(over)}`);
    }
  };
  check(0, [], false);
  for (let i = 0; i < length; i++) {
    const op = OPS[Math.floor(rand() * OPS.length)];
    trace.push(op);
    const prevGen = s.getAccessContext().generation;
    const prevReadable = readableOwners(s);
    let sameRun = true;
    switch (op) {
      case 'online':
      case 'offline':
      case 'reject':
      case 'flaky5xx':
      case 'malformed':
        w.mode = op;
        break;
      case 'signInA':
      case 'signInB':
      case 'signIn': {
        if (op !== 'signIn') w.auth.pending = op === 'signInA' ? 'owner-a' : 'owner-b';
        // Review H1: switching away from the readable owner's credential locks before the switch.
        const next = w.auth.pending ?? w.auth.user ?? 'owner-a';
        if (prevReadable.length > 0 && prevReadable[0] !== next) w.last = { kind: 'switch' };
        await s.signIn();
        break;
      }
      case 'signOut':
        await s.signOut();
        w.last = { kind: 'signout' };
        break;
      case 'verify': {
        const before = w.last;
        const wasRejected = s.getAccessContext().state === 'rejected';
        await s.verify();
        if (wasRejected) {
          if (s.getAccessContext().state !== 'rejected') fail('P5: a background verify left the rejected state');
          if (w.last.kind === 'served') w.last = before; // answered, but not an unlock
        }
        break;
      }
      case 'markExpired':
        s.markExpired();
        break;
      case 'restart':
        s = createSession(deps);
        await s.boot();
        sameRun = false;
        break;
    }
    check(prevGen, prevReadable, sameRun);
  }
  return trace;
}

describe('QA property: session and access invariants hold for random operation sequences', () => {
  it('P1–P4 over 400 seeded sequences of 30 operations, exercising every operation', async () => {
    const seen = new Set<Op>();
    for (let seed = 1; seed <= 400; seed++) for (const op of await runSequence(seed, 30)) seen.add(op);
    // Guards against a vacuous property: every kind of operation was actually generated.
    expect([...seen].sort()).toEqual([...OPS].sort());
  }, 60_000);

  it('a hand-picked adversarial sequence: A verified, offline, expire, sign in as B offline, restart offline, B online', async () => {
    const { w, deps } = world();
    const s = createSession(deps);
    await s.boot();
    expect(await s.verify()).toBe('verified');
    w.mode = 'offline';
    s.markExpired();
    w.auth.pending = 'owner-b';
    expect(await s.signIn()).toBe('unreachable');
    expect(decideAccess(copyOf('owner-b'), s.getAccessContext()).allowed).toBe(false);
    const cold = createSession(deps);
    await cold.boot();
    expect(decideAccess(copyOf('owner-b'), cold.getAccessContext()).allowed).toBe(false);
    w.mode = 'online';
    const g = cold.getAccessContext().generation;
    expect(await cold.verify()).toBe('verified');
    expect(readableOwners(cold)).toEqual(['owner-b']);
    expect(cold.getAccessContext().generation).toBeGreaterThan(g);
  });
});
