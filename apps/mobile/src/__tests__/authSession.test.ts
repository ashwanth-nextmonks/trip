/**
 * WP-OFFLINE-GAPS: AuthClient and the verified offline identity binding (src/auth). Synthetic identities only; the
 * binding's owner always comes from the (fake) GET /v1/session answer, never from X-Dev-User.
 */
import * as SecureStore from 'expo-secure-store';

import { ApiError, OfflineError, api, getAuthClient, resolveAppVariant, setAuthClient } from '../api/client';
import { DEV_SIGNED_OUT_KEY, DEV_USER_KEY, DevAuthClient, NoAuthClient, createAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, createSession, getAccessContext, parseBinding, type SessionDeps } from '../auth/session';
import { setTestAccess, testBinding } from '../test-utils/session';

const URL = 'https://api.synthetic.invalid';

function memKv(): KeyValueStore & { map: Map<string, string>; failGet?: boolean; failDel?: boolean } {
  const map = new Map<string, string>();
  const kv = {
    map,
    failGet: false,
    failDel: false,
    get: async (k: string) => {
      if (kv.failGet) throw new Error('keystore unavailable');
      return map.get(k) ?? null;
    },
    set: async (k: string, v: string) => void map.set(k, v),
    del: async (k: string) => {
      if (kv.failDel) throw new Error('keystore unavailable');
      map.delete(k);
    },
  };
  return kv;
}

const answer = (owner = 'user-a', instance = 'inst-1') => ({ owner_id: owner, server_instance_id: instance, auth_mode: 'dev' });

/** What the fixture client's credentialSubject() returns (review M-R3-1: boot restores only a tied binding). */
const SUBJECT = 'synthetic-subject-user-a';

function makeSession(over: Partial<SessionDeps> = {}) {
  const store = memKv();
  // A credential-less client that can still tie its (constant) credential to a binding; a plain NoAuthClient cannot,
  // so boot() would restore nothing (fail closed) and the boot/verify tests below would pass vacuously.
  const client: AuthClient = Object.assign(new NoAuthClient(), { credentialSubject: async () => SUBJECT });
  const fetchIdentity = jest.fn<Promise<unknown>, [AbortSignal]>(async () => answer());
  const deps: SessionDeps = {
    apiBaseUrl: `${URL}/`,
    store,
    authClient: () => client,
    fetchIdentity,
    now: () => new Date('2026-10-22T08:00:00Z'),
    timeoutMs: 1_000,
    ...over,
  };
  return { s: createSession(deps), store: deps.store as ReturnType<typeof memKv>, fetchIdentity: deps.fetchIdentity as typeof fetchIdentity, deps };
}

describe('DevAuthClient (development variant only)', () => {
  it('first launch with nothing stored uses the default development user', async () => {
    const c = new DevAuthClient('dev-traveler', memKv());
    expect(await c.headers()).toEqual({ 'X-Dev-User': 'dev-traveler' });
  });

  it('sign-out clears the user and a restart does not sign the default user back in', async () => {
    const kv = memKv();
    const c = new DevAuthClient('dev-traveler', kv);
    await c.signIn();
    expect(kv.map.get(DEV_USER_KEY)).toBe('dev-traveler');
    await c.signOut();
    expect(await c.headers()).toEqual({});
    expect(kv.map.has(DEV_USER_KEY)).toBe(false);
    expect(kv.map.get(DEV_SIGNED_OUT_KEY)).toBe('1');
    const restarted = new DevAuthClient('dev-traveler', kv);
    expect(await restarted.headers()).toEqual({});
  });

  it('selectUser validates the id; signIn persists the chosen user', async () => {
    const kv = memKv();
    const c = new DevAuthClient('dev-traveler', kv);
    for (const bad of ['', 'a b', 'x'.repeat(65), 'ä', 'a/b']) expect(() => c.selectUser(bad)).toThrow(/1–64 letters/);
    c.selectUser('owner-b_2');
    await c.signIn();
    expect(await c.headers()).toEqual({ 'X-Dev-User': 'owner-b_2' });
    expect(await new DevAuthClient('dev-traveler', kv).headers()).toEqual({ 'X-Dev-User': 'owner-b_2' });
  });

  it('the user id is stored in the secure store, this device only, while unlocked', async () => {
    const set = jest.spyOn(SecureStore, 'setItemAsync');
    await new DevAuthClient('dev-traveler').signIn();
    expect(set).toHaveBeenCalledWith(DEV_USER_KEY, 'dev-traveler', { keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY });
    set.mockRestore();
  });

  it('simulateRejection sends no identity (so the server answers a real 401)', async () => {
    const c = new DevAuthClient('dev-traveler', memKv());
    c.simulateRejection(true);
    expect(await c.headers()).toEqual({});
    c.simulateRejection(false);
    expect(await c.headers()).toEqual({ 'X-Dev-User': 'dev-traveler' });
  });

  it('an unreadable secure store means nobody is signed in (fail closed)', async () => {
    const kv = memKv();
    kv.failGet = true;
    expect(await new DevAuthClient('dev-traveler', kv).headers()).toEqual({});
  });
});

describe('dev auth client is never created for non-development variants', () => {
  it.each(['production', 'preview', 'staging', '', 'Development'])('variant %p gets NoAuthClient', (variant) => {
    const c = createAuthClient(variant, 'dev-traveler');
    expect(c.kind).toBe('none');
    expect(c).not.toBeInstanceOf(DevAuthClient);
  });

  it('a production build sends no X-Dev-User on any request', async () => {
    const prev = { variant: process.env.EXPO_PUBLIC_APP_VARIANT, url: process.env.EXPO_PUBLIC_API_URL };
    process.env.EXPO_PUBLIC_APP_VARIANT = 'production';
    process.env.EXPO_PUBLIC_API_URL = URL;
    const fetchMock = jest.fn(async () => ({ ok: true, status: 200, json: async () => [] }));
    global.fetch = fetchMock as unknown as typeof fetch;
    try {
      await jest.isolateModulesAsync(async () => {
        const client = jest.requireActual<typeof import('../api/client')>('../api/client');
        expect(client.getAuthClient().kind).toBe('none');
        // No identity is established in a production build (and here no session registered the lock check: fail
        // closed), so a private request is refused before sending; GET /v1/session is the one request that goes out.
        await expect(client.api.get('/v1/trips')).rejects.toBeInstanceOf(client.SessionLockedError);
        expect(fetchMock).not.toHaveBeenCalled();
        await client.request('GET', client.SESSION_PATH);
      });
      const headers = (fetchMock.mock.calls[0] as unknown as [string, { headers: Record<string, string> }])[1].headers;
      expect(headers['X-Dev-User']).toBeUndefined();
      expect(headers.Authorization).toBeUndefined();
    } finally {
      process.env.EXPO_PUBLIC_APP_VARIANT = prev.variant;
      process.env.EXPO_PUBLIC_API_URL = prev.url;
      if (prev.variant === undefined) delete process.env.EXPO_PUBLIC_APP_VARIANT;
      if (prev.url === undefined) delete process.env.EXPO_PUBLIC_API_URL;
    }
  });
});

describe('session: boot from the persisted binding', () => {
  it('no binding: none (everything locked)', async () => {
    const { s } = makeSession();
    expect(await s.boot()).toBe('none');
    expect(s.getAccessContext().binding).toBeNull();
  });

  it('an active binding for this API URL: offline_trusted (no online check needed)', async () => {
    const { s, store, fetchIdentity } = makeSession();
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, owner_id: 'user-a', credential_subject: SUBJECT })));
    expect(await s.boot()).toBe('offline_trusted');
    expect(s.getAccessContext().binding?.owner_id).toBe('user-a');
    expect(fetchIdentity).not.toHaveBeenCalled();
  });

  it('review M-R3-1: an active binding a plain NoAuthClient cannot tie to its credential (or one without a subject) is not restored', async () => {
    const plain = new NoAuthClient();
    const a = makeSession({ authClient: () => plain });
    a.store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, owner_id: 'user-a', credential_subject: SUBJECT })));
    expect(await a.s.boot()).toBe('none');
    const b = makeSession();
    b.store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, owner_id: 'user-a' })));
    expect(await b.s.boot()).toBe('none');
  });

  it('a rejected binding stays locked across a cold start', async () => {
    const { s, store } = makeSession();
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, status: 'rejected' })));
    expect(await s.boot()).toBe('rejected');
  });

  it('review M1 (D2 follow-up): a background check before boot() never lifts a persisted rejection', async () => {
    const { s, store } = makeSession(); // the server would answer 200 for user-a
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, owner_id: 'user-a', status: 'rejected' })));
    expect(await s.verify()).not.toBe('verified');
    expect(s.getAccessContext().state).toBe('rejected');
    expect(await s.boot()).toBe('rejected');
    expect(JSON.parse(store.map.get(BINDING_KEY)!)).toMatchObject({ status: 'rejected' });
  });

  it.each([
    ['another API URL', (kv: ReturnType<typeof memKv>) => kv.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: 'https://other.synthetic.invalid' })))],
    ['malformed JSON', (kv: ReturnType<typeof memKv>) => kv.map.set(BINDING_KEY, '{not json')],
    ['missing owner', (kv: ReturnType<typeof memKv>) => kv.map.set(BINDING_KEY, JSON.stringify({ ...testBinding({ api_base_url: URL }), owner_id: '' }))],
    ['secure store unreadable', (kv: ReturnType<typeof memKv>) => void (kv.failGet = true)],
  ])('missing/unreadable binding (%s) locks all: none', async (_n, prep) => {
    const { s, store } = makeSession();
    prep(store);
    expect(await s.boot()).toBe('none');
  });
});

describe('session: verify against GET /v1/session', () => {
  it('200: verified; the binding (owner and instance from the server only, no token) is persisted', async () => {
    const { s, store } = makeSession();
    await s.boot();
    const g0 = s.getAccessContext().generation;
    expect(await s.verify()).toBe('verified');
    const ctx = s.getAccessContext();
    expect(ctx).toMatchObject({ state: 'verified', apiBaseUrl: URL });
    expect(ctx.generation).toBe(g0 + 1);
    const stored = JSON.parse(store.map.get(BINDING_KEY)!);
    expect(stored).toEqual({
      v: 1, api_base_url: URL, owner_id: 'user-a', server_instance_id: 'inst-1', auth_mode: 'dev',
      verified_at: '2026-10-22T08:00:00.000Z', status: 'active', credential_subject: SUBJECT,
    });
    expect(JSON.stringify(stored)).not.toMatch(/token|Bearer|X-Dev-User|dev-traveler/i);
  });

  it.each([
    ['network error', () => Promise.reject(new OfflineError('Network request failed')), 'unreachable'],
    ['5xx', () => Promise.reject(new ApiError(503, 'HTTP_ERROR', 'x')), 'error'],
    ['malformed body', async () => ({ owner_id: 42 }), 'error'],
    ['empty instance', async () => ({ owner_id: 'user-a', server_instance_id: ' ', auth_mode: 'dev' }), 'error'],
    ['array body', async () => [answer()], 'error'],
  ] as const)('%s after reconnect is NOT a rejection: offline_trusted access is kept', async (_n, impl, result) => {
    const { s, store, fetchIdentity } = makeSession();
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, owner_id: 'user-a', credential_subject: SUBJECT })));
    await s.boot();
    const before = s.getAccessContext();
    fetchIdentity.mockImplementation(impl as () => Promise<unknown>);
    expect(await s.verify()).toBe(result);
    expect(s.getAccessContext()).toBe(before);
    expect(JSON.parse(store.map.get(BINDING_KEY)!).status).toBe('active');
  });

  it('timeout after reconnect is NOT a rejection', async () => {
    jest.useFakeTimers();
    try {
      const { s, store, fetchIdentity } = makeSession();
      store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, credential_subject: SUBJECT })));
      await s.boot();
      fetchIdentity.mockImplementation(() => new Promise(() => {}));
      const p = s.verify();
      await jest.advanceTimersByTimeAsync(1_000);
      expect(await p).toBe('unreachable');
      expect(s.getAccessContext().state).toBe('offline_trusted');
    } finally {
      jest.useRealTimers();
    }
  });

  it.each([401, 403])('authoritative %i after reconnect: locked, persisted across a cold start, binding kept as rejected', async (status) => {
    const { s, store, fetchIdentity, deps } = makeSession();
    store.map.set(BINDING_KEY, JSON.stringify(testBinding({ api_base_url: URL, owner_id: 'user-a', credential_subject: SUBJECT })));
    await s.boot();
    fetchIdentity.mockRejectedValue(new ApiError(status, 'UNAUTHENTICATED', 'x'));
    expect(await s.verify()).toBe('rejected');
    expect(s.getAccessContext().state).toBe('rejected');
    expect(JSON.parse(store.map.get(BINDING_KEY)!)).toMatchObject({ owner_id: 'user-a', status: 'rejected' });
    const cold = createSession(deps); // app restart, offline
    expect(await cold.boot()).toBe('rejected');
  });

  it('an account switch (another owner verified) changes the generation and the binding', async () => {
    const { s, fetchIdentity } = makeSession();
    await s.verify();
    const g = s.getAccessContext().generation;
    fetchIdentity.mockResolvedValue(answer('user-b'));
    expect(await s.verify()).toBe('verified');
    expect(s.getAccessContext().binding?.owner_id).toBe('user-b');
    expect(s.getAccessContext().generation).toBeGreaterThan(g);
  });

  it('overlapping verify calls share one request', async () => {
    const { s, fetchIdentity } = makeSession();
    await Promise.all([s.verify(), s.verify(), s.verify()]);
    expect(fetchIdentity).toHaveBeenCalledTimes(1);
  });
});

describe('session: sign-out, sign-in, expiry', () => {
  it('explicit sign-out locks synchronously (before any await) and deletes the binding', async () => {
    const { s, store } = makeSession();
    await s.verify();
    const g = s.getAccessContext().generation;
    const p = s.signOut();
    expect(s.getAccessContext()).toMatchObject({ state: 'signed_out', binding: null, generation: g + 1 }); // synchronous
    await p;
    expect(store.map.has(BINDING_KEY)).toBe(false);
  });

  it('after sign-out, verify does not sign in again by itself', async () => {
    const { s, fetchIdentity } = makeSession();
    await s.verify();
    await s.signOut();
    fetchIdentity.mockClear();
    expect(await s.verify()).toBe('signed_out');
    expect(fetchIdentity).not.toHaveBeenCalled();
  });

  it('a verify answer that arrives after sign-out is discarded', async () => {
    const { s, fetchIdentity, store } = makeSession();
    let release!: (v: unknown) => void;
    fetchIdentity.mockImplementation(() => new Promise((r) => (release = r)));
    const p = s.verify();
    // Review round 2 (L-b): from `none` the check first reads the signed-out marker, so the request goes out one
    // tick later; wait for it to be sent before signing out (was: sent synchronously).
    for (let i = 0; i < 3 && !release; i++) await new Promise((r) => setImmediate(r));
    await s.signOut();
    release(answer());
    expect(await p).toBe('stale');
    expect(s.getAccessContext().state).toBe('signed_out');
    expect(store.map.has(BINDING_KEY)).toBe(false);
  });

  it('if the binding cannot be deleted, sign-out still locks, surfaces the error, and a cold start stays locked', async () => {
    const { s, store, deps } = makeSession();
    await s.verify();
    store.failDel = true;
    await expect(s.signOut()).rejects.toThrow('keystore unavailable');
    expect(s.getAccessContext().state).toBe('signed_out');
    store.failDel = false;
    // Review round 2 (L-b): the signed-out marker is now written on every sign-out, so the cold start reports
    // `signed_out` (was `rejected`, from the binding marked rejected, which is still written). Locked either way.
    expect(await createSession(deps).boot()).toBe('signed_out');
    expect(JSON.parse(store.map.get(BINDING_KEY)!).status).toBe('rejected');
  });

  it('sign in again as the same owner: verified (unlock)', async () => {
    const client: AuthClient = { kind: 'dev', headers: async () => ({}), signIn: async () => undefined, signOut: async () => undefined, onUnauthorized: async () => undefined };
    const { s } = makeSession({ authClient: () => client });
    await s.verify();
    await s.signOut();
    expect(await s.signIn()).toBe('verified');
    expect(s.getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: 'user-a' } });
  });

  it('sign-in in a build without sign-in (NoAuthClient) fails and stays locked', async () => {
    const { s } = makeSession();
    await s.signOut();
    await expect(s.signIn()).rejects.toMatchObject({ code: 'AUTH_PROVIDER_NOT_CONFIGURED' });
    expect(s.getAccessContext().state).toBe('signed_out');
  });

  it('expired live credential: offline_trusted via the saved binding (same generation); next verify returns to verified', async () => {
    const { s } = makeSession();
    await s.verify();
    const g = s.getAccessContext().generation;
    s.markExpired();
    expect(s.getAccessContext()).toMatchObject({ state: 'offline_trusted', generation: g });
    expect(await s.verify()).toBe('verified');
    expect(s.getAccessContext()).toMatchObject({ state: 'verified', generation: g });
  });

  it('parseBinding rejects anything but a complete v1 binding', () => {
    expect(parseBinding(JSON.stringify(testBinding()))).not.toBeNull();
    for (const bad of [null, '', '[]', '{"v":2}', JSON.stringify({ ...testBinding(), status: 'maybe' })]) expect(parseBinding(bad)).toBeNull();
  });
});

describe('api client: 401/403 locks the session only for the current credential', () => {
  const mockFetch = jest.fn();
  let original: AuthClient;
  beforeEach(() => {
    original = getAuthClient();
    global.fetch = mockFetch as unknown as typeof fetch;
    mockFetch.mockReset();
  });
  afterEach(() => setAuthClient(original));

  function fakeClient(user: { id: string }): AuthClient & { onUnauthorized: jest.Mock } {
    return {
      kind: 'dev',
      headers: async () => ({ 'X-Dev-User': user.id }),
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: jest.fn(async () => undefined),
    };
  }
  const unauthorized = (status = 401) => ({ ok: false, status, json: async () => ({ detail: { code: 'UNAUTHENTICATED', message: 'x' } }) });

  it.each([401, 403])('a %i for the current credential rejects the session and tells the AuthClient', async (status) => {
    const client = fakeClient({ id: 'user-a' });
    setAuthClient(client);
    mockFetch.mockResolvedValue(unauthorized(status));
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status });
    expect(client.onUnauthorized).toHaveBeenCalledWith({ 'X-Dev-User': 'user-a' });
    expect(getAccessContext().state).toBe('rejected');
  });

  it('a stale 401 from the previous identity does not lock the new one', async () => {
    const user = { id: 'user-a' };
    const client = fakeClient(user);
    setAuthClient(client);
    let release!: (v: unknown) => void;
    mockFetch.mockImplementation(() => new Promise((r) => (release = r)));
    const p = api.get('/v1/trips');
    await new Promise((r) => setImmediate(r));
    user.id = 'user-b'; // switched while the request was in flight
    setTestAccess('verified', testBinding({ owner_id: 'user-b' }));
    release(unauthorized());
    await expect(p).rejects.toMatchObject({ status: 401 });
    expect(client.onUnauthorized).not.toHaveBeenCalled();
    expect(getAccessContext()).toMatchObject({ state: 'verified', binding: { owner_id: 'user-b' } });
  });

  it('a 401 from a client that was replaced meanwhile does not lock the new client’s session', async () => {
    const old = fakeClient({ id: 'user-a' });
    setAuthClient(old);
    let release!: (v: unknown) => void;
    mockFetch.mockImplementation(() => new Promise((r) => (release = r)));
    const p = api.get('/v1/trips');
    await new Promise((r) => setImmediate(r));
    setAuthClient(fakeClient({ id: 'user-a' }));
    release(unauthorized());
    await expect(p).rejects.toMatchObject({ status: 401 });
    expect(getAccessContext().state).toBe('verified');
  });
});

describe('a release bundle is development only when explicitly built as a local test build (WP-OFFLINE-GAPS-FINAL)', () => {
  // Review finding (privacy M2): a local release build inherits EXPO_PUBLIC_APP_VARIANT=development from a developer's
  // .env and would otherwise ship DevAuthClient (anyone can type another user's id).
  it('development under __DEV__ (Metro) stays development', () => {
    expect(resolveAppVariant('development', true, undefined)).toBe('development');
    expect(resolveAppVariant(undefined, true, undefined)).toBe('development');
  });

  it('development in a release bundle without the local-test flag becomes production', () => {
    expect(resolveAppVariant('development', false, undefined)).toBe('production');
    expect(resolveAppVariant('development', false, '0')).toBe('production');
    expect(createAuthClient(resolveAppVariant('development', false, undefined), 'dev-traveler').kind).toBe('none');
  });

  it('the local test build (EXPO_PUBLIC_LOCAL_TEST_BUILD=1) keeps development; other variants are unchanged', () => {
    expect(resolveAppVariant('development', false, '1')).toBe('development');
    expect(resolveAppVariant(undefined, false, undefined)).toBe('production');
    expect(resolveAppVariant('preview', false, '1')).toBe('preview');
    expect(resolveAppVariant('production', true, undefined)).toBe('production');
  });
});
