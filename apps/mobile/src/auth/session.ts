/**
 * The identity offline copies are bound to (WP-OFFLINE-GAPS). One module-level instance (`session`) plus a factory
 * for tests.
 *
 * States:
 * - none: no established identity (first launch, unreadable or missing binding) -> every copy locked.
 * - offline_trusted: a binding verified earlier is persisted and still active; used while the live credential cannot
 *   be checked (offline, expired) -> that owner's copies are readable without an online refresh.
 * - verified: GET /v1/session answered for the current credential just now.
 * - rejected: the server answered 401/403 for the current credential -> locked (persisted across restarts), copies
 *   and keys kept, user asked to sign in again.
 * - signed_out: explicit sign-out -> locked at once; copies and keys kept.
 *
 * The binding's owner and instance come ONLY from the server's /v1/session answer, never from UI state or DEV_USER.
 * No token or other credential is ever stored in it.
 *
 * `generation` changes synchronously (before any await) whenever the set of readable copies could change: any move
 * between a readable and a locked state, or a different binding identity. Moves between `verified` and
 * `offline_trusted` with the same binding do not change it (access is identical), so a reconnect does not tear the
 * screens down.
 */
import { API_URL, ApiError, OfflineError, getAuthClient, request, setUnauthorizedListener } from '../api/client';
import { secureKeyValueStore, type AuthClient, type KeyValueStore } from './index';

/** Trailing slashes do not make a different server. */
export const normalizeBaseUrl = (url: string) => url.replace(/\/+$/, '');

export const BINDING_KEY = 'trip.auth.offline_binding.v1';
export const VERIFY_TIMEOUT_MS = 10_000;

export type SessionState = 'none' | 'offline_trusted' | 'verified' | 'rejected' | 'signed_out';

export type Binding = {
  v: 1;
  api_base_url: string;
  owner_id: string;
  server_instance_id: string;
  auth_mode: string;
  verified_at: string;
  status: 'active' | 'rejected';
};

export type AccessContext = Readonly<{
  state: SessionState;
  generation: number;
  binding: Binding | null;
  /** Normalised API base URL this build talks to. */
  apiBaseUrl: string;
}>;

export type VerifyResult = 'verified' | 'unreachable' | 'error' | 'rejected' | 'signed_out' | 'stale';

export const accessAllowedState = (s: SessionState) => s === 'verified' || s === 'offline_trusted';

const nonEmpty = (v: unknown): v is string => typeof v === 'string' && v.trim() !== '' && v.length <= 256;

export function parseBinding(raw: string | null): Binding | null {
  if (!raw) return null;
  try {
    const b = JSON.parse(raw) as Record<string, unknown>;
    if (!b || typeof b !== 'object' || b.v !== 1) return null;
    if (!nonEmpty(b.api_base_url) || !nonEmpty(b.owner_id) || !nonEmpty(b.server_instance_id)) return null;
    if (b.status !== 'active' && b.status !== 'rejected') return null;
    return {
      v: 1,
      api_base_url: b.api_base_url,
      owner_id: b.owner_id,
      server_instance_id: b.server_instance_id,
      auth_mode: typeof b.auth_mode === 'string' ? b.auth_mode : 'unknown',
      verified_at: typeof b.verified_at === 'string' ? b.verified_at : '',
      status: b.status,
    };
  } catch {
    return null;
  }
}

/** Strict reading of the GET /v1/session body; null when it is not exactly usable. */
export function parseSessionIdentity(body: unknown): { owner_id: string; server_instance_id: string; auth_mode: string } | null {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return null;
  const b = body as Record<string, unknown>;
  if (!nonEmpty(b.owner_id) || !nonEmpty(b.server_instance_id) || !nonEmpty(b.auth_mode)) return null;
  return { owner_id: b.owner_id, server_instance_id: b.server_instance_id, auth_mode: b.auth_mode };
}

export type SessionDeps = {
  apiBaseUrl: string;
  store: KeyValueStore;
  authClient: () => AuthClient;
  /** GET /v1/session with the current AuthClient's headers. */
  fetchIdentity: (signal: AbortSignal) => Promise<unknown>;
  now: () => Date;
  timeoutMs: number;
};

export type Session = ReturnType<typeof createSession>;

export function createSession(deps: SessionDeps) {
  let ctx: AccessContext = { state: 'none', generation: 0, binding: null, apiBaseUrl: normalizeBaseUrl(deps.apiBaseUrl) };
  const listeners = new Set<() => void>();
  /** Read through a function: TypeScript must not narrow `ctx` across awaits (it changes meanwhile). */
  const stateNow = (): SessionState => ctx.state;
  let booted = false;
  let inflight: Promise<VerifyResult> | null = null;
  // Binding writes and deletes run in call order, so a sign-out's delete can never be overtaken by an earlier write.
  let chain: Promise<unknown> = Promise.resolve();
  const enqueue = <T,>(op: () => Promise<T>): Promise<T> => {
    const run = chain.then(op, op);
    chain = run.catch(() => undefined);
    return run;
  };

  const accessKey = (c: Pick<AccessContext, 'state' | 'binding'>) =>
    accessAllowedState(c.state) && c.binding
      ? JSON.stringify([c.binding.api_base_url, c.binding.owner_id, c.binding.server_instance_id])
      : `locked:${c.state}`;

  /** Synchronous: callers rely on the new state and generation being visible before their next await. */
  function set(state: SessionState, binding: Binding | null) {
    const prev = ctx;
    const bump = accessKey(prev) !== accessKey({ state, binding });
    if (!bump && prev.state === state && prev.binding === binding) return;
    ctx = { state, binding, apiBaseUrl: prev.apiBaseUrl, generation: prev.generation + (bump ? 1 : 0) };
    for (const l of [...listeners]) l();
  }

  async function persist(binding: Binding): Promise<void> {
    try {
      await enqueue(() => deps.store.set(BINDING_KEY, JSON.stringify(binding)));
    } catch (e) {
      // Never leave an older binding behind that a cold start could trust instead.
      await enqueue(() => deps.store.del(BINDING_KEY)).catch(() => undefined);
      throw e;
    }
  }

  async function reject(): Promise<void> {
    if (!accessAllowedState(ctx.state)) return; // nothing readable to lock (or locked already)
    const b = ctx.binding;
    set('rejected', b);
    if (b) await persist({ ...b, status: 'rejected' }).catch(() => undefined);
  }

  async function runVerify(): Promise<VerifyResult> {
    if (ctx.state === 'signed_out') return 'signed_out';
    const gen = ctx.generation;
    const ctl = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const timeout = new Promise<never>((_, rej) => {
      timer = setTimeout(() => {
        ctl.abort();
        rej(new OfflineError('Session check timed out'));
      }, deps.timeoutMs);
    });
    let body: unknown;
    try {
      body = await Promise.race([deps.fetchIdentity(ctl.signal), timeout]);
    } catch (e) {
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        if (ctx.generation === gen) await reject();
        return 'rejected';
      }
      // Transport failure, timeout, 5xx, misconfiguration: NOT a rejection. Nothing changes.
      return e instanceof OfflineError ? 'unreachable' : 'error';
    } finally {
      clearTimeout(timer);
    }
    if (ctx.generation !== gen || stateNow() === 'signed_out') return 'stale';
    const id = parseSessionIdentity(body);
    if (!id) return 'error';
    const binding: Binding = {
      v: 1,
      api_base_url: ctx.apiBaseUrl,
      owner_id: id.owner_id,
      server_instance_id: id.server_instance_id,
      auth_mode: id.auth_mode,
      verified_at: deps.now().toISOString(),
      status: 'active',
    };
    const prev = ctx.binding;
    const changed = !prev || prev.owner_id !== binding.owner_id || prev.server_instance_id !== binding.server_instance_id || prev.api_base_url !== binding.api_base_url;
    if (changed && ctx.state !== 'none') set('none', null); // the previous identity's copies lock at once
    const genWrite = ctx.generation;
    try {
      await persist(binding);
    } catch {
      return 'error';
    }
    if (ctx.generation !== genWrite) return 'stale';
    set('verified', binding);
    return 'verified';
  }

  function verify(): Promise<VerifyResult> {
    inflight ??= runVerify().finally(() => {
      inflight = null;
    });
    return inflight;
  }

  return {
    getAccessContext: (): AccessContext => ctx,

    subscribe(fn: () => void): () => void {
      listeners.add(fn);
      return () => {
        listeners.delete(fn);
      };
    },

    /** Reads the persisted binding once. Any read failure leaves the state `none` (everything locked). */
    async boot(): Promise<SessionState> {
      if (booted) return ctx.state;
      booted = true;
      const gen = ctx.generation;
      let binding: Binding | null = null;
      try {
        binding = parseBinding(await deps.store.get(BINDING_KEY));
      } catch {
        binding = null;
      }
      if (ctx.generation !== gen || ctx.state !== 'none') return ctx.state; // something newer happened meanwhile
      if (!binding || binding.api_base_url !== ctx.apiBaseUrl) set('none', null);
      else if (binding.status === 'rejected') set('rejected', binding);
      else set('offline_trusted', binding);
      return ctx.state;
    },

    /** Checks the current credential with the server. Overlapping calls share one request. */
    verify,

    reject,

    /** Signs in with the AuthClient (dev: the selected user), then verifies with the server. */
    async signIn(): Promise<VerifyResult> {
      await deps.authClient().signIn();
      await inflight?.catch(() => undefined); // a check started before signing in speaks for the old state
      if (ctx.state === 'signed_out') set('none', null);
      return verify();
    },

    /**
     * Locks every copy immediately (synchronously), then deletes the binding and signs the AuthClient out. Copies
     * and keys are kept. If the binding cannot be deleted the session stays locked and the error is thrown.
     */
    async signOut(): Promise<void> {
      const prev = ctx.binding;
      set('signed_out', null);
      let failure: unknown = null;
      try {
        await enqueue(() => deps.store.del(BINDING_KEY));
      } catch (e) {
        failure = e;
        // At least make a cold start come up locked.
        if (prev) await enqueue(() => deps.store.set(BINDING_KEY, JSON.stringify({ ...prev, status: 'rejected' }))).catch(() => undefined);
      }
      try {
        await deps.authClient().signOut();
      } catch (e) {
        failure ??= e;
      }
      if (failure) throw failure;
    },

    /** Development/test: the live credential counts as expired; the persisted binding keeps copies readable. */
    markExpired(): void {
      if (accessAllowedState(ctx.state) && ctx.binding?.status === 'active') set('offline_trusted', ctx.binding);
    },

    /** Tests only (throws outside Jest): put the session in a given state. */
    forceForTests(state: SessionState, binding: Binding | null, apiBaseUrl?: string): void {
      if (process.env.NODE_ENV !== 'test') throw new Error('forceForTests is for tests only');
      if (apiBaseUrl !== undefined) ctx = { ...ctx, apiBaseUrl: normalizeBaseUrl(apiBaseUrl) };
      booted = true;
      const prevGen = ctx.generation;
      set(state, binding);
      if (ctx.generation === prevGen) {
        ctx = { ...ctx, generation: prevGen + 1 }; // a reset is always a new generation
        for (const l of [...listeners]) l();
      }
    },
  };
}

export const session = createSession({
  apiBaseUrl: API_URL,
  store: secureKeyValueStore,
  authClient: getAuthClient,
  fetchIdentity: (signal) => request<unknown>('GET', '/v1/session', undefined, undefined, signal),
  now: () => new Date(),
  timeoutMs: VERIFY_TIMEOUT_MS,
});

setUnauthorizedListener(() => void session.reject());

export const getAccessContext = (): AccessContext => session.getAccessContext();
