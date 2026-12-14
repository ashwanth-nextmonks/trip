/**
 * WP-PROVIDERS-INTEGRATION: the provider branch's auth seams on top of the offline identity binding (ADR 0004/0005).
 * Synthetic identities only.
 */
import { DevAuthClient, NoAuthClient, OidcAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, createSession, type SessionDeps } from '../auth/session';

type Env = Record<string, string | undefined>;
const guard = jest.requireActual<{ releaseAuthGuardError: (env: Env) => string | null }>('../../plugins/withReleaseAuthGuard')
  .releaseAuthGuardError;

const URL = 'https://api.synthetic.invalid';

function memKv(): KeyValueStore & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return { map, get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

function makeSession(client: AuthClient, authMode: string, store = memKv()) {
  const fetchIdentity = jest.fn<Promise<unknown>, [AbortSignal]>(async () => ({
    owner_id: 'user-a',
    server_instance_id: 'inst-1',
    auth_mode: authMode,
  }));
  const deps: SessionDeps = {
    apiBaseUrl: `${URL}/`,
    store,
    authClient: () => client,
    fetchIdentity,
    now: () => new Date('2026-10-22T08:00:00Z'),
    timeoutMs: 1_000,
  };
  return { s: createSession(deps), store };
}

async function oidcWithToken(token = 'tok-a') {
  const c = new OidcAuthClient(memKv());
  await c.storeAccessToken(token);
  return c;
}

describe('session: the server must have authenticated the caller the way this client signs in', () => {
  it.each([
    ['dev client, oidc server', () => Promise.resolve(new DevAuthClient('user-a', memKv())), 'oidc'],
    ['oidc client, dev server', () => oidcWithToken(), 'dev'],
    ['oidc client, unknown mode', () => oidcWithToken(), 'saml'],
    ['dev client, unknown mode', () => Promise.resolve(new DevAuthClient('user-a', memKv())), 'magic-link'],
  ])('%s: nothing is bound and nothing unlocks', async (_n, make, mode) => {
    const { s, store } = makeSession(await make(), mode);
    await s.boot();
    expect(await s.verify()).toBe('error');
    expect(s.getAccessContext().state).not.toBe('verified');
    expect(store.map.has(BINDING_KEY)).toBe(false);
  });

  it.each([
    ['dev', () => Promise.resolve(new DevAuthClient('user-a', memKv()))],
    ['oidc', () => oidcWithToken()],
  ] as const)('a %s client with a matching auth_mode is verified and bound', async (mode, make) => {
    const { s, store } = makeSession(await make(), mode);
    await s.boot();
    expect(await s.verify()).toBe('verified');
    expect(JSON.parse(store.map.get(BINDING_KEY)!)).toMatchObject({ owner_id: 'user-a', auth_mode: mode });
  });
});

describe('OIDC client and the offline binding', () => {
  it('a cold start restores nothing for an OIDC credential until a real sign-in records its subject', async () => {
    const store = memKv();
    const client = await oidcWithToken();
    const first = makeSession(client, 'oidc', store);
    await first.s.boot();
    expect(await first.s.verify()).toBe('verified');
    // Restart (same device store, same token): without credentialSubject the binding cannot be tied to the token.
    const again = makeSession(client, 'oidc', store);
    expect(await again.s.boot()).toBe('none');
  });

  it('sign-out locks at once, deletes the token and keeps the device store free of it', async () => {
    const tokens = memKv();
    const client = new OidcAuthClient(tokens);
    await client.storeAccessToken('tok-secret');
    const { s, store } = makeSession(client, 'oidc');
    await s.boot();
    await s.verify();
    await s.signOut();
    expect(s.getAccessContext().state).toBe('signed_out');
    expect(await client.headers()).toEqual({});
    expect(tokens.map.size).toBe(0);
    expect([...store.map.values()].join()).not.toMatch(/tok-secret/);
  });

  it('a 401 is compare-and-delete: a token stored meanwhile survives', async () => {
    const client = await oidcWithToken('old');
    await client.storeAccessToken('new');
    await client.onUnauthorized({ Authorization: 'Bearer old' });
    expect(await client.headers()).toEqual({ Authorization: 'Bearer new' });
  });

  it('NoAuthClient (every non-development build without OIDC) can never sign in', async () => {
    await expect(new NoAuthClient().signIn()).rejects.toMatchObject({ code: 'AUTH_PROVIDER_NOT_CONFIGURED' });
    await expect(new OidcAuthClient(memKv()).signIn()).rejects.toMatchObject({ code: 'AUTH_PROVIDER_NOT_CONFIGURED' });
  });
});

describe('release auth guard knows EXPO_PUBLIC_AUTH_MODE', () => {
  it.each(['production', 'preview'])('%s with EXPO_PUBLIC_AUTH_MODE=dev is refused', (v) => {
    expect(guard({ APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v, EXPO_PUBLIC_AUTH_MODE: 'dev' })).toMatch(/EXPO_PUBLIC_AUTH_MODE/);
    expect(guard({ EAS_BUILD_PROFILE: v, APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v, EXPO_PUBLIC_AUTH_MODE: 'dev' })).toMatch(
      /EXPO_PUBLIC_AUTH_MODE/,
    );
  });

  it.each(['production', 'preview'])('%s with an unknown EXPO_PUBLIC_AUTH_MODE is refused', (v) => {
    expect(guard({ APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v, EXPO_PUBLIC_AUTH_MODE: 'saml' })).toMatch(/EXPO_PUBLIC_AUTH_MODE/);
  });

  it.each(['production', 'preview'])('%s with oidc or no auth mode passes (it fails closed at runtime)', (v) => {
    expect(guard({ APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v, EXPO_PUBLIC_AUTH_MODE: 'oidc' })).toBeNull();
    expect(guard({ APP_VARIANT: v, EXPO_PUBLIC_APP_VARIANT: v })).toBeNull();
  });

  it('development builds may use either mode', () => {
    expect(guard({ APP_VARIANT: 'development', EXPO_PUBLIC_APP_VARIANT: 'development', EXPO_PUBLIC_AUTH_MODE: 'dev' })).toBeNull();
    expect(guard({ EAS_BUILD_PROFILE: 'development', EXPO_PUBLIC_APP_VARIANT: 'development', EXPO_PUBLIC_AUTH_MODE: 'oidc' })).toBeNull();
  });
});
