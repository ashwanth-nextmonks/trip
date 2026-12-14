/**
 * The identity offline copies are bound to (WP-OFFLINE-GAPS). One module-level instance (`session`) plus a factory
 * for tests.
 *
 * States:
 * - none: no established identity (first launch, unreadable or missing binding) -> every copy locked.
 * - offline_trusted: a binding verified earlier is persisted and still active; used while the live credential cannot
 *   be checked (offline, expired) -> that owner's copies are readable without an online refresh.
 * - verified: GET /v1/session answered for the current credential just now.
 * - rejected: the server answered 401 (or a 403 with an AUTH_REJECTION_CODES code) for the current credential -> locked (persisted across restarts), copies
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
import {
  API_URL,
  ApiError,
  OfflineError,
  SESSION_PATH,
  getAuthClient,
  isAuthRejection,
  request,
  setSessionLockCheck,
  setUnauthorizedListener,
} from '../api/client';
import { secureKeyValueStore, type AuthClient, type KeyValueStore } from './index';

/** Trailing slashes do not make a different server. */
export const normalizeBaseUrl = (url: string) => url.replace(/\/+$/, '');

export const BINDING_KEY = 'trip.auth.offline_binding.v1';
/**
 * Written first on every explicit sign-out (review L-b): boot() then comes up `signed_out`, and a background verify
 * never leaves `none` while it is stored (fail closed, also when a later sign-out step failed and a credential stayed
 * on disk). Cleared only when a credential the user explicitly signed in with after that sign-out is verified.
 * Holds no identity.
 */
export const SIGNED_OUT_MARKER_KEY = 'trip.auth.signed_out.v1';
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
  /**
   * AuthClient.credentialSubject() read with the credential /v1/session verified (review M-R3-1); absent when the
   * client cannot tell. A non-development binding without it is never restored by boot().
   */
  credential_subject?: string;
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

/**
 * Private ONLINE data needs an established identity too (WP-OFFLINE-FINAL-CLOSURE): in every other state (`none`,
 * `rejected`, `signed_out`) no private request is sent and a late answer is discarded (src/api/client.ts). Only
 * GET /v1/session goes out, so a verify (and for `rejected`, only an explicit sign-in) establishes it. In the
 * readable states the server decides per request; network failures never lock.
 */
export const privateDataLocked = (s: SessionState) => !accessAllowedState(s);

/**
 * In-memory fingerprint of the credential headers a binding was verified with (never persisted). For development
 * sign-in it is the X-Dev-User value; for OIDC the bearer header. Lets downloads and legacy recovery prove that the
 * requests they are about to send carry the credential the binding speaks for (WP-OFFLINE-GAPS review H1).
 */
export const credentialFingerprint = (h: Record<string, string>) =>
  JSON.stringify(Object.keys(h).sort().map((k) => [k, h[k]]));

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
      ...(nonEmpty(b.credential_subject) ? { credential_subject: b.credential_subject } : {}),
    };
  } catch {
    return null;
  }
}

/** Strict reading of the GET /v1/session body; null when it is not exactly usable. */
/** auth_mode values GET /v1/session may return; anything else is treated as unverified (never unlocks a copy). */
export const SESSION_AUTH_MODES: readonly string[] = ['dev', 'oidc'];

/**
 * Whether a GET /v1/session answer's auth_mode fits the AuthClient that sent the request: a known mode, and for a
 * dev or oidc client exactly its own (a 'none' client sends no identity, so a real server never answers it 200).
 */
export function authModeMatches(kind: AuthClient['kind'], authMode: string): boolean {
  if (!SESSION_AUTH_MODES.includes(authMode)) return false;
  return kind === 'none' || kind === authMode;
}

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
  /**
   * The running boot() (null once it settled). A background check waits for it (D2, native Android acceptance): the
   * root layout listens for AppState 'active' before boot() resolves, and Android emits it on the cold start. A check
   * started from the not-yet-booted `none` state would otherwise ignore the persisted binding (a stored rejection or
   * signed-out marker is only read by boot) or, when boot then restored it, be discarded as stale with the post-boot
   * check joined to it, leaving the session `offline_trusted` although the server answered.
   */
  let booting: Promise<SessionState> | null = null;
  let inflight: Promise<VerifyResult> | null = null;
  /**
   * Fingerprint of the credential the current binding was verified (or, at boot, restored) with; null = none known.
   * ANY_FOR_TESTS is set only by forceForTests (throws outside Jest).
   */
  const ANY_FOR_TESTS = 'any-credential-for-tests';
  let verifiedFp: string | null = null;
  const headersOf = async (client: AuthClient) => client.peekHeaders?.() ?? (await client.headers());
  const fpMatches = (fp: string | null, h: Record<string, string>) =>
    fp !== null && (fp === ANY_FOR_TESTS || credentialFingerprint(h) === fp);
  /** AuthClient.credentialSubject(), when the client implements it and returns a usable value (review M-R3-1). */
  const subjectOf = async (client: AuthClient): Promise<string | null> => {
    const s = client.credentialSubject ? await client.credentialSubject() : null;
    return nonEmpty(s) ? s : null;
  };
  /**
   * Boot's fail-closed rule (review M-R3-1): a persisted binding is restored only if the credential on disk is
   * provably the one it was verified with. Development sign-in: the server echoes X-Dev-User as owner_id. Any other
   * client: credentialSubject() must equal the subject recorded at verification; a client that cannot tell (or a
   * binding without one) restores nothing, and copies stay locked until /v1/session answers.
   */
  const credentialTiedTo = async (client: AuthClient, h: Record<string, string>, b: Binding): Promise<boolean> => {
    // A binding verified under another auth mode (e.g. an OIDC owner, and now a development client) is never restored.
    if (!authModeMatches(client.kind, b.auth_mode)) return false;
    if (client.kind === 'dev') return h['X-Dev-User'] === b.owner_id;
    if (b.credential_subject === undefined) return false;
    return (await subjectOf(client)) === b.credential_subject;
  };
  /**
   * Sign-in epoch (review H-R1): incremented when a sign-in starts and again when its AuthClient.signIn() settles
   * (the credential may have changed). A /v1/session answer is applied only if no sign-in started or finished since
   * its request was sent, and none is pending; while one is pending, a background verify does nothing ('stale').
   */
  let signInEpoch = 0;
  let signInsPending = 0;
  /**
   * True once an explicit sign-in's AuthClient.signIn() succeeded in this run (reset by sign-out): from then on the
   * user chose the credential, so a background check may verify it even before the signed-out marker is cleared.
   */
  let signedInThisRun = false;
  const signInQuiet = (epoch: number) => signInsPending === 0 && signInEpoch === epoch;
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

  function notify() {
    for (const l of [...listeners]) l();
  }

  /**
   * The one place the H-R1 invariant is enforced (review H-R1 c): the session is never readable while the credential
   * the AuthClient sends right now (peekHeaders, when it can tell synchronously) differs from the one the binding was
   * verified with. Runs on every getAccessContext() and at the start of every session operation, so any future
   * interleaving that lets the credential change under a readable session fails closed at the next read.
   *
   * A credential that is now EMPTY was cleared outside the session (onUnauthorized after a rejection): the session
   * becomes `rejected` (only an explicit sign-in unlocks). Any other mismatch locks to `none` and makes the stored
   * binding unusable, so a cold start cannot trust it either. The state change is synchronous (the context returned
   * is already locked, with a new generation); listeners are told in a microtask because this may run inside a
   * React render (useSyncExternalStore's getSnapshot).
   */
  function enforceCredential(): void {
    if (!accessAllowedState(ctx.state) || verifiedFp === null || verifiedFp === ANY_FOR_TESTS) return;
    let h: Record<string, string> | null;
    try {
      h = deps.authClient().peekHeaders?.() ?? null;
    } catch {
      h = null;
      // cannot tell synchronously: credentialIsVerified() and the verify paths check asynchronously
    }
    if (h === null || credentialFingerprint(h) === verifiedFp) return;
    const prev = ctx.binding;
    const cleared = Object.keys(h).length === 0;
    verifiedFp = null;
    ctx = {
      state: cleared && prev ? 'rejected' : 'none',
      binding: cleared && prev ? prev : null,
      apiBaseUrl: ctx.apiBaseUrl,
      generation: ctx.generation + 1,
    };
    queueMicrotask(notify);
    if (cleared && prev) void persistRejected(prev);
    else void makeBindingUnusable(prev).catch(() => enqueue(() => deps.store.set(SIGNED_OUT_MARKER_KEY, '1')).catch(() => undefined));
  }

  /** Brings the stored binding in line with the live state (after a write that turned out to be stale). */
  async function syncStoredBinding(): Promise<void> {
    const c = ctx;
    if (accessAllowedState(c.state) && c.binding) await persist(c.binding);
    else if (c.state === 'rejected' && c.binding) await persist({ ...c.binding, status: 'rejected' });
    else await makeBindingUnusable(null);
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

  /**
   * Makes a rejection survive a restart (review L-c): the binding is stored as `rejected`; if that write fails it is
   * deleted; if that fails too, the signed-out marker is written (boot then comes up `signed_out`). If all three
   * secure-store writes fail the lock holds for this run only: best effort, documented in ADR 0004 row G.
   */
  async function persistRejected(b: Binding): Promise<void> {
    try {
      await enqueue(() => deps.store.set(BINDING_KEY, JSON.stringify({ ...b, status: 'rejected' })));
      return;
    } catch {
      // fall through
    }
    try {
      await enqueue(() => deps.store.del(BINDING_KEY));
      return;
    } catch {
      // fall through
    }
    await enqueue(() => deps.store.set(SIGNED_OUT_MARKER_KEY, '1')).catch(() => undefined);
  }

  /**
   * Counts every reject() call, also those that find nothing readable to lock (review L-R3-1: during a sign-in the
   * session is locked, yet the rejection must not be lost): a cancelled sign-in never restores across one.
   */
  let rejections = 0;

  async function reject(): Promise<void> {
    rejections += 1;
    enforceCredential();
    // Nothing readable, yet the credential was rejected (a first launch, a sign-in from `signed_out`): `rejected`
    // without a binding, so a background 200 cannot establish it either; only an explicit sign-in does. While a
    // sign-in is pending the counter above carries the rejection (review L-R3-1).
    if (ctx.state === 'none' && signInsPending === 0) set('rejected', null);
    if (!accessAllowedState(ctx.state)) return; // nothing readable to lock (or locked already)
    const b = ctx.binding;
    set('rejected', b);
    if (b) await persistRejected(b);
  }

  /**
   * `explicit`: started by signIn(). A `rejected` session leaves that state only through an explicit sign-in; a
   * background check (boot, AppState, the account screen) may confirm the server answers, but never unlocks it.
   */
  async function runVerify(explicit: boolean): Promise<VerifyResult> {
    // A background check speaks only about the state boot restored (see `booting`); signIn() needs no wait: boot
    // restores nothing once a sign-in started.
    // A check that runs before boot() was ever called boots first, so the persisted binding (a stored rejection, the
    // signed-out marker) is read whoever calls first (review M1); otherwise it waits for a running boot.
    if (!explicit) await startBoot().catch(() => undefined);
    enforceCredential();
    if (ctx.state === 'signed_out') return 'signed_out';
    // While a sign-in is switching the credential, a background check speaks for nothing (review H-R1 a).
    if (!explicit && signInsPending > 0) return 'stale';
    if (!explicit && ctx.state === 'none' && !signedInThisRun) {
      // Review L-b: a stored signed-out marker (or one that cannot be read) means the user signed out, maybe with a
      // credential left on disk: a background check never signs back in. Only an explicit sign-in does.
      const g0 = ctx.generation;
      let marker: boolean;
      try {
        marker = (await deps.store.get(SIGNED_OUT_MARKER_KEY)) !== null;
      } catch {
        marker = true;
      }
      if (marker) {
        if (ctx.generation === g0 && ctx.state === 'none' && !signedInThisRun) set('signed_out', null);
        return stateNow() === 'signed_out' ? 'signed_out' : 'stale';
      }
      if (ctx.generation !== g0 || signInsPending > 0) return 'stale';
    }
    const gen = ctx.generation;
    const epoch = signInEpoch;
    const client = deps.authClient();
    let sentFp: string;
    let sentSubject: string | null;
    try {
      sentFp = credentialFingerprint(await headersOf(client)); // what fetchIdentity sends (same AuthClient)
      sentSubject = await subjectOf(client);
    } catch {
      return 'error';
    }
    /** The answer may be applied only for the credential that is current now, with no sign-in since it was sent. */
    const stillCurrent = async () => {
      if (!signInQuiet(epoch)) return false;
      let now: string;
      let subject: string | null;
      try {
        const c = deps.authClient();
        now = credentialFingerprint(await headersOf(c));
        subject = await subjectOf(c);
      } catch {
        return false;
      }
      return now === sentFp && subject === sentSubject && signInQuiet(epoch);
    };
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
      if (e instanceof ApiError && isAuthRejection(e.status, e.code)) {
        // A rejection from before a sign-in, or of a credential replaced by ANOTHER one meanwhile, locks nothing. (An
        // empty credential now is the rejected one cleared by onUnauthorized: the rejection still stands.)
        if (!signInQuiet(epoch)) return 'stale';
        let nowH: Record<string, string> | null;
        try {
          nowH = await headersOf(deps.authClient());
        } catch {
          nowH = null;
        }
        if (nowH !== null && Object.keys(nowH).length > 0 && credentialFingerprint(nowH) !== sentFp) return 'stale';
        if (!signInQuiet(epoch)) return 'stale';
        if (ctx.generation === gen) await reject();
        return 'rejected';
      }
      // Transport failure, timeout, 5xx, a permission 403, misconfiguration: NOT a rejection. Nothing changes.
      return e instanceof OfflineError ? 'unreachable' : 'error';
    } finally {
      clearTimeout(timer);
    }
    // The answer speaks for the credential that was sent; if another one is current now, or a sign-in started or
    // finished since it was sent, it binds nothing and writes nothing.
    if (!(await stillCurrent())) return 'stale';
    if (ctx.generation !== gen || stateNow() === 'signed_out') return 'stale';
    const id = parseSessionIdentity(body);
    if (!id) return 'error';
    // The server must have authenticated the caller the way this client signs in (WP-PROVIDERS-INTEGRATION): an
    // unknown auth_mode, or a dev/oidc mismatch (e.g. a development client talking to an OIDC server), binds nothing.
    if (!authModeMatches(client.kind, id.auth_mode)) return 'error';
    if (!explicit && stateNow() === 'rejected') return 'rejected'; // only an explicit sign-in lifts a rejection
    const binding: Binding = {
      v: 1,
      api_base_url: ctx.apiBaseUrl,
      owner_id: id.owner_id,
      server_instance_id: id.server_instance_id,
      auth_mode: id.auth_mode,
      verified_at: deps.now().toISOString(),
      status: 'active',
      ...(sentSubject !== null ? { credential_subject: sentSubject } : {}),
    };
    const prev = ctx.binding;
    const changed = !prev || prev.owner_id !== binding.owner_id || prev.server_instance_id !== binding.server_instance_id || prev.api_base_url !== binding.api_base_url;
    if (changed && ctx.state !== 'none') set('none', null); // the previous identity's copies lock at once
    if (changed) verifiedFp = null;
    const genWrite = ctx.generation;
    try {
      await persist(binding);
    } catch {
      return 'error';
    }
    /** Something changed while writing: the stored binding must say what the live state says, not what we wrote. */
    const staleAfterWrite = async (): Promise<VerifyResult> => {
      await syncStoredBinding().catch(() => undefined);
      return 'stale';
    };
    if (ctx.generation !== genWrite || !(await stillCurrent())) return staleAfterWrite();
    // The marker goes once a credential the user explicitly signed in with (this check, or an earlier sign-in of this
    // run) is verified; a failed delete leaves the next start locked (fail closed).
    if (explicit || signedInThisRun) await enqueue(() => deps.store.del(SIGNED_OUT_MARKER_KEY)).catch(() => undefined);
    if (ctx.generation !== genWrite || !(await stillCurrent())) return staleAfterWrite();
    verifiedFp = sentFp;
    set('verified', binding);
    return 'verified';
  }

  /**
   * Durably makes the stored binding unusable for a cold start: deleted, or (if the delete fails) marked rejected.
   * Throws when neither worked, so the caller can stop before the credential changes.
   */
  async function makeBindingUnusable(prev: Binding | null): Promise<void> {
    try {
      await enqueue(() => deps.store.del(BINDING_KEY));
    } catch (e) {
      if (!prev) throw e;
      await enqueue(() => deps.store.set(BINDING_KEY, JSON.stringify({ ...prev, status: 'rejected' })));
    }
  }

  /** `rejections`: the reject() count when the sign-in started. */
  type Restorable = { binding: Binding; fp: string; generation: number; rejections: number };

  /**
   * Review L-a. signIn() locks and makes the stored binding unusable BEFORE the AuthClient's sign-in (an OIDC
   * browser flow can end with the app killed and a new subject's tokens stored: a cold start must not trust the old
   * binding then). If that sign-in fails or is cancelled and the credential is provably unchanged (same fingerprint
   * as the one the binding was verified with), nothing changed hands: the binding is written back and the owner's
   * copies are readable again as `offline_trusted` (a later verify confirms it online). Anything else, or anything
   * that happened meanwhile (another sign-in, sign-out, a newer state), leaves it locked: fail closed but recoverable.
   * A rejection reported while the sign-in was pending (review L-R3-1) is applied instead of the restore: the session
   * becomes `rejected` for that binding and the rejection is persisted as usual (only an explicit sign-in lifts it).
   */
  async function restoreAfterFailedSignIn(client: AuthClient, r: Restorable, epoch: number): Promise<void> {
    const untouched = () => ctx.generation === r.generation && ctx.state === 'none' && signInEpoch === epoch && signInsPending === 1;
    const sameCredential = async () => {
      try {
        return credentialFingerprint(await headersOf(client)) === r.fp && client === deps.authClient();
      } catch {
        return false;
      }
    };
    if (!untouched()) return;
    if (rejections !== r.rejections) {
      set('rejected', { ...r.binding, status: 'rejected' });
      await persistRejected(r.binding);
      return;
    }
    if (!(await sameCredential()) || !untouched()) return;
    const restored: Binding = { ...r.binding, status: 'active' };
    try {
      await persist(restored);
    } catch {
      return; // persist() removed it again: stays locked
    }
    if (!untouched() || !(await sameCredential()) || !untouched() || rejections !== r.rejections) {
      await syncStoredBinding().catch(() => undefined);
      if (untouched() && rejections !== r.rejections) {
        set('rejected', { ...r.binding, status: 'rejected' });
        await persistRejected(r.binding);
      }
      return;
    }
    verifiedFp = r.fp;
    set('offline_trusted', restored);
  }

  /** boot(): runs bootOnce at most once; a call while it runs waits for the same result. */
  function startBoot(): Promise<SessionState> {
    if (booting) return booting;
    if (booted) return Promise.resolve(ctx.state);
    booted = true;
    const run: Promise<SessionState> = bootOnce().finally(() => {
      if (booting === run) booting = null;
    });
    booting = run;
    return run;
  }

  /** boot()'s single run (see boot()). */
  async function bootOnce(): Promise<SessionState> {
    const gen = ctx.generation;
    const epoch = signInEpoch;
    let binding: Binding | null = null;
    let signedOutMarker = false;
    try {
      signedOutMarker = (await deps.store.get(SIGNED_OUT_MARKER_KEY)) !== null;
      binding = parseBinding(await deps.store.get(BINDING_KEY));
    } catch {
      binding = null;
    }
    if (signedOutMarker) {
      if (ctx.generation === gen && ctx.state === 'none') set('signed_out', null);
      return ctx.state;
    }
    let fp: string | null = null;
    if (binding && binding.status === 'active') {
      try {
        const client = deps.authClient();
        const h = await client.headers();
        // Only a credential provably tied to the binding restores it (fail closed; this only ever refuses).
        if (!(await credentialTiedTo(client, h, binding))) binding = null;
        else fp = credentialFingerprint(h);
      } catch {
        binding = null; // cannot tell which credential is current: locked
      }
    }
    if (ctx.generation !== gen || ctx.state !== 'none') return ctx.state; // something newer happened meanwhile
    if (!signInQuiet(epoch)) return ctx.state; // a sign-in ran or runs meanwhile: restore nothing, stay locked
    verifiedFp = fp;
    if (!binding || binding.api_base_url !== ctx.apiBaseUrl) set('none', null);
    else if (binding.status === 'rejected') set('rejected', binding);
    else set('offline_trusted', binding);
    return ctx.state;
  }

  function verify(explicit = false): Promise<VerifyResult> {
    if (explicit) {
      // Never joins a background check: that one may not lift a rejection.
      const run: Promise<VerifyResult> = runVerify(true).finally(() => {
        if (inflight === run) inflight = null;
      });
      inflight = run;
      return run;
    }
    if (!inflight) {
      const run: Promise<VerifyResult> = runVerify(false).finally(() => {
        if (inflight === run) inflight = null;
      });
      inflight = run;
    }
    return inflight;
  }

  return {
    getAccessContext: (): AccessContext => {
      enforceCredential();
      return ctx;
    },

    subscribe(fn: () => void): () => void {
      listeners.add(fn);
      return () => {
        listeners.delete(fn);
      };
    },

    /**
     * Reads the persisted binding once. Any read failure leaves the state `none` (everything locked). Restores nothing
     * if a sign-in was pending when boot started, or started or finished while it ran (review M-R3-1: the credential
     * it read may already be the new one): that sign-in's own verify decides. A second call while it runs waits for
     * the same result (never the pre-boot state).
     */
    boot: startBoot,

    /**
     * Background check of the current credential (boot, AppState). Overlapping calls share one request. It never
     * lifts a `rejected` state: only signIn() does. It first waits for a running boot().
     */
    verify: (): Promise<VerifyResult> => verify(false),

    reject,

    /** Signs in with the AuthClient (dev: the selected user), then verifies with the server. */
    async signIn(): Promise<VerifyResult> {
      enforceCredential();
      const client = deps.authClient();
      const rejectionsAtStart = rejections;
      // Synchronously, before any await: from here until AuthClient.signIn() settles no background check applies.
      signInEpoch += 1;
      signInsPending += 1;
      let pending = true;
      const done = () => {
        if (pending) signInsPending -= 1;
        pending = false;
      };
      /** What was readable before this sign-in locked it: restored if the AuthClient fails without a new credential. */
      let restorable: Restorable | null = null;
      try {
        /** Fingerprint the readable state speaks for, to compare after the AuthClient signed in (null: unknown). */
        let expectFp: string | null = null;
        if (accessAllowedState(ctx.state)) {
          // Synchronously, before the AuthClient switches: unless the next credential is KNOWN to be the one the
          // binding was verified with, the current owner's copies lock now (generation bump) and the stored binding
          // is made unusable before the new credential is persisted. Unlocked again only by a verified /v1/session
          // answer.
          let next: Record<string, string> | null = null;
          let now: Record<string, string> | null = null;
          try {
            next = client.peekNextHeaders?.() ?? null;
            now = client.peekHeaders?.() ?? null;
          } catch {
            next = null;
          }
          const same =
            next !== null &&
            (verifiedFp === ANY_FOR_TESTS
              ? now !== null && credentialFingerprint(next) === credentialFingerprint(now)
              : fpMatches(verifiedFp, next));
          if (!same) {
            const prev = ctx.binding;
            const prevFp = verifiedFp === ANY_FOR_TESTS ? (now ? credentialFingerprint(now) : null) : verifiedFp;
            set('none', null);
            verifiedFp = null;
            await makeBindingUnusable(prev); // throws: the credential is not switched
            if (prev && prevFp !== null) restorable = { binding: prev, fp: prevFp, generation: ctx.generation, rejections: rejectionsAtStart };
          } else {
            expectFp = verifiedFp === ANY_FOR_TESTS ? credentialFingerprint(next!) : verifiedFp;
          }
        }
        try {
          await client.signIn();
        } catch (e) {
          signInEpoch += 1;
          if (restorable) await restoreAfterFailedSignIn(client, restorable, signInEpoch);
          throw e;
        }
        signInEpoch += 1; // the credential may have changed: no answer sent before this point applies
        signedInThisRun = true;
        // Review H-R1 b: still readable (a known same-credential sign-in) only if the credential really is that one.
        if (accessAllowedState(ctx.state)) {
          let nowH: Record<string, string> | null = null;
          try {
            nowH = await headersOf(client);
          } catch {
            nowH = null;
          }
          const ok = nowH !== null && (expectFp !== null ? credentialFingerprint(nowH) === expectFp : fpMatches(verifiedFp, nowH));
          if (!ok && accessAllowedState(ctx.state)) {
            const prev = ctx.binding;
            set('none', null);
            verifiedFp = null;
            await makeBindingUnusable(prev).catch(() =>
              enqueue(() => deps.store.set(SIGNED_OUT_MARKER_KEY, '1')).catch(() => undefined),
            );
          }
        }
        await inflight?.catch(() => undefined); // a check started before signing in speaks for the old state
      } finally {
        done();
      }
      if (ctx.state === 'signed_out') set('none', null);
      return verify(true);
    },

    /**
     * Locks every copy immediately (synchronously), then deletes the binding and signs the AuthClient out. Copies
     * and keys are kept. If the binding cannot be deleted the session stays locked and the error is thrown.
     */
    async signOut(): Promise<void> {
      const prev = ctx.binding;
      set('signed_out', null);
      verifiedFp = null;
      signedInThisRun = false;
      let failure: unknown = null;
      // Review L-b: the signed-out marker is written on EVERY sign-out, first, so that whichever later step fails
      // (the binding, or the AuthClient keeping its credential on disk) a cold start comes up signed out and no
      // background check signs back in. Cleared only by a verified explicit sign-in.
      const marked = await enqueue(() => deps.store.set(SIGNED_OUT_MARKER_KEY, '1'))
        .then(() => true)
        .catch(() => false);
      const del = () => enqueue(() => deps.store.del(BINDING_KEY));
      const markRejected = (b: Binding) => enqueue(() => deps.store.set(BINDING_KEY, JSON.stringify({ ...b, status: 'rejected' })));
      if (marked || !prev) {
        // The marker locks a cold start: the binding goes (else it is kept as rejected).
        try {
          await del();
        } catch (e) {
          failure = e;
          if (prev) await markRejected(prev).catch(() => undefined);
        }
      } else {
        // No marker: a binding kept as `rejected` is the durable lock (only an explicit sign-in lifts it), else it goes.
        try {
          await markRejected(prev);
        } catch (e) {
          failure = e;
          await del().catch(() => undefined);
        }
      }
      try {
        await deps.authClient().signOut();
      } catch (e) {
        failure ??= e;
      }
      // A marker that could not be written is not reported on its own: the binding step already locks a cold start.
      if (failure) throw failure;
    },

    /**
     * True only while copies are readable AND the credential the AuthClient sends right now is the one the binding
     * was verified with (and nothing changed while reading it). Downloads and legacy recovery check it before
     * sending and before writing.
     */
    async credentialIsVerified(): Promise<boolean> {
      const fp = verifiedFp;
      const gen = ctx.generation;
      if (fp === null || !accessAllowedState(ctx.state)) return false;
      let h: Record<string, string>;
      try {
        h = await headersOf(deps.authClient());
      } catch {
        return false;
      }
      return ctx.generation === gen && verifiedFp === fp && fpMatches(fp, h);
    },

    /**
     * Synchronous pre-check for the same rule, from peekHeaders(): false = definitely not the verified credential,
     * null = cannot tell without waiting (callers then rely on credentialIsVerified() before writing).
     */
    credentialIsVerifiedNow(): boolean | null {
      const fp = verifiedFp;
      if (fp === null || !accessAllowedState(ctx.state)) return false;
      let h: Record<string, string> | null;
      try {
        h = deps.authClient().peekHeaders?.() ?? null;
      } catch {
        return false;
      }
      return h === null ? null : fpMatches(fp, h);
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
      verifiedFp = accessAllowedState(state) && binding ? ANY_FOR_TESTS : null;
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
  fetchIdentity: (signal) => request<unknown>('GET', SESSION_PATH, undefined, undefined, signal),
  now: () => new Date(),
  timeoutMs: VERIFY_TIMEOUT_MS,
});

setUnauthorizedListener(() => void session.reject());
setSessionLockCheck(() => privateDataLocked(session.getAccessContext().state));

export const getAccessContext = (): AccessContext => session.getAccessContext();
