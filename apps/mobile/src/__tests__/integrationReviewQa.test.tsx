/**
 * Independent QA review of WP-PROVIDERS-INTEGRATION (mobile). Only behaviour the existing suites do not pin:
 * - the committed API contract's SessionIdentity.auth_mode enum vs the modes this app knows;
 * - a cold start must not restore a binding that a DIFFERENT auth mode verified (boot vs verify asymmetry);
 * - a runtime AuthClient swap (dev -> oidc) while verified, end to end through the session;
 * - the OIDC credential-expiry lifecycle with a subject-capable client: offline cold start for the legitimate owner,
 *   then 401 -> compare-and-delete -> persisted rejection that a background check cannot lift;
 * - DraftScreen must not present the mock test double as a real AI assistant.
 * Synthetic identities and tokens only. This is Jest (simulation), not device evidence.
 */
import { readFileSync } from 'fs';
import { join } from 'path';

import { render, screen, waitFor } from '@testing-library/react-native';

import { ApiError, OfflineError } from '../api/client';
import type { AiStatus } from '../api/types';
import { ACCESS_TOKEN_KEY, AUTH_MODES, DevAuthClient, OidcAuthClient, type AuthClient, type KeyValueStore } from '../auth';
import { BINDING_KEY, SESSION_AUTH_MODES, createSession, parseBinding, type Binding, type SessionDeps } from '../auth/session';
import { DraftScreen } from '../screens/DraftScreen';
import { validation, version } from '../test-utils/fixtures';

const URL = 'https://api.synthetic.invalid';
const INST = 'inst-qa-1';
const OIDC_OWNER = `oidc_${'Q'.repeat(43)}`; // the server's 48-character oidc_ namespace

function memKv(): KeyValueStore & { map: Map<string, string> } {
  const map = new Map<string, string>();
  return { map, get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

function deps(store: KeyValueStore, authClient: () => AuthClient, fetchIdentity: SessionDeps['fetchIdentity']): SessionDeps {
  return { apiBaseUrl: URL, store, authClient, fetchIdentity, now: () => new Date('2026-10-23T15:00:00Z'), timeoutMs: 1_000 };
}

const binding = (over: Partial<Binding> = {}): Binding => ({
  v: 1,
  api_base_url: URL,
  owner_id: 'dev-a',
  server_instance_id: INST,
  auth_mode: 'dev',
  verified_at: '2026-10-22T07:00:00.000Z',
  status: 'active',
  ...over,
});

const flush = () => new Promise((r) => setTimeout(r, 0));

describe('API contract: GET /v1/session auth_mode', () => {
  it('the committed openapi.json enum is exactly the set the app accepts and can build a client for', () => {
    const spec = JSON.parse(readFileSync(join(__dirname, '../../../../packages/contracts/openapi.json'), 'utf8'));
    const mode = spec.components.schemas.SessionIdentity.properties.auth_mode;
    expect([...mode.enum].sort()).toEqual([...SESSION_AUTH_MODES].sort());
    expect([...mode.enum].sort()).toEqual([...AUTH_MODES].sort());
    expect(spec.components.schemas.SessionIdentity.required.sort()).toEqual(['auth_mode', 'owner_id', 'server_instance_id']);
  });
});

describe('cold start: a binding is restored only for the auth mode that verified it', () => {
  it('a dev binding is restored for the development client with the same user (baseline)', async () => {
    const store = memKv();
    store.map.set(BINDING_KEY, JSON.stringify(binding()));
    const s = createSession(deps(store, () => new DevAuthClient('dev-a', memKv()), async () => new Promise(() => {})));
    expect(await s.boot()).toBe('offline_trusted');
  });

  it('a dev binding is never restored for an OIDC client (build switched EXPO_PUBLIC_AUTH_MODE dev -> oidc)', async () => {
    const store = memKv();
    store.map.set(BINDING_KEY, JSON.stringify(binding()));
    const tokens = memKv();
    tokens.map.set(ACCESS_TOKEN_KEY, 'tok-x');
    const s = createSession(deps(store, () => new OidcAuthClient(tokens), async () => new Promise(() => {})));
    expect(await s.boot()).toBe('none');
  });

  it('was BUG (fixed in review round): a binding verified under OIDC is never restored for a development client, even with X-Dev-User equal to the OIDC owner id', async () => {
    // A development build may use either EXPO_PUBLIC_AUTH_MODE on the same install (release guard allows both), so the
    // OIDC owner's binding can be on disk when the build goes back to dev sign-in. The server refuses "oidc_" dev
    // users (tests/test_auth_oidc.py), but DevAuthClient accepts the id and boot() only compares X-Dev-User with
    // owner_id, never binding.auth_mode with the client kind (runVerify does, via authModeMatches).
    const store = memKv();
    store.map.set(BINDING_KEY, JSON.stringify(binding({ owner_id: OIDC_OWNER, auth_mode: 'oidc', credential_subject: 'subj-q' })));
    // Layer 1 (fix): DevAuthClient refuses the server-reserved oidc_ prefix, like the server.
    expect(() => new DevAuthClient('fallback', memKv()).selectUser(OIDC_OWNER)).toThrow(/letters, digits/);
    // Layer 2 (fix): even a development client that sends that id (e.g. stored by an older app) restores nothing,
    // because boot() requires the binding's auth_mode to match the client kind.
    const dev: AuthClient = {
      kind: 'dev',
      headers: async () => ({ 'X-Dev-User': OIDC_OWNER }),
      peekHeaders: () => ({ 'X-Dev-User': OIDC_OWNER }),
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: async () => undefined,
    };
    const s = createSession(deps(store, () => dev, async () => new Promise(() => {})));
    expect(await s.boot()).toBe('none'); // before the fix: 'offline_trusted' -> the OIDC owner's copies were readable
  });
});

describe('account switching: runtime AuthClient swap dev -> oidc while verified', () => {
  it('locks at the next read, makes the stored binding unusable, and binds only the new OIDC identity', async () => {
    const store = memKv();
    const dev = new DevAuthClient('dev-a', memKv());
    const oidc = new OidcAuthClient(memKv());
    await oidc.storeAccessToken('tok-b'); // peekHeaders() answers synchronously
    let current: AuthClient = dev;
    const fetchIdentity = jest.fn(async () =>
      current.kind === 'dev'
        ? { owner_id: 'dev-a', server_instance_id: INST, auth_mode: 'dev' }
        : { owner_id: OIDC_OWNER, server_instance_id: INST, auth_mode: 'oidc' },
    );
    const s = createSession(deps(store, () => current, fetchIdentity));
    await s.boot();
    expect(await s.verify()).toBe('verified');
    const g0 = s.getAccessContext().generation;
    expect(parseBinding(store.map.get(BINDING_KEY) ?? null)).toMatchObject({ owner_id: 'dev-a', auth_mode: 'dev' });

    current = oidc;
    const ctx = s.getAccessContext();
    expect(ctx.state).toBe('none');
    expect(ctx.binding).toBeNull();
    expect(ctx.generation).toBeGreaterThan(g0);
    await flush();
    expect(store.map.has(BINDING_KEY)).toBe(false); // a cold start cannot trust the dev owner's binding either
    expect(await s.credentialIsVerified()).toBe(false);

    expect(await s.verify()).toBe('verified');
    expect(s.getAccessContext().binding).toMatchObject({ owner_id: OIDC_OWNER, auth_mode: 'oidc' });
  });
});

/** The OIDC seam with the subject persistence the contract (docs/AUTH_INTEGRATION.md) asks of the real sign-in. */
class SubjectOidc extends OidcAuthClient {
  constructor(private readonly tokens: KeyValueStore) {
    super(tokens);
  }
  async credentialSubject(): Promise<string | null> {
    return (await this.tokens.get(ACCESS_TOKEN_KEY)) ? 'synthetic-subject-q' : null;
  }
}

describe('credential expiry (OIDC)', () => {
  it('offline cold start keeps the owner readable; the 401 after reconnecting locks durably and only sign-in lifts it', async () => {
    const tokens = memKv();
    const bindings = memKv();
    const ok = async () => ({ owner_id: OIDC_OWNER, server_instance_id: INST, auth_mode: 'oidc' });

    // 1. Online: verified and bound with the credential subject.
    const c1 = new SubjectOidc(tokens);
    await c1.storeAccessToken('tok-a');
    const s1 = createSession(deps(bindings, () => c1, ok));
    await s1.boot();
    expect(await s1.verify()).toBe('verified');
    expect(parseBinding(bindings.map.get(BINDING_KEY) ?? null)).toMatchObject({ credential_subject: 'synthetic-subject-q' });

    // 2. Cold start offline (the token may have expired meanwhile; nobody can tell): the legitimate owner reads.
    const c2 = new SubjectOidc(tokens);
    let mode: 'offline' | 'expired' = 'offline';
    const s2 = createSession(
      deps(bindings, () => c2, async () => {
        if (mode === 'offline') throw new OfflineError('no network');
        await c2.onUnauthorized({ Authorization: 'Bearer tok-a' }); // what src/api/client.ts does on a 401
        throw new ApiError(401, 'UNAUTHENTICATED', 'Token expired');
      }),
    );
    expect(await s2.boot()).toBe('offline_trusted');
    expect(await s2.verify()).toBe('unreachable');
    expect(s2.getAccessContext().state).toBe('offline_trusted');
    expect(s2.getAccessContext().binding?.owner_id).toBe(OIDC_OWNER);

    // 3. Reconnect: the server rejects the expired token.
    mode = 'expired';
    expect(await s2.verify()).toBe('rejected');
    expect(s2.getAccessContext().state).toBe('rejected');
    expect(tokens.map.has(ACCESS_TOKEN_KEY)).toBe(false); // compare-and-delete removed the rejected token
    await flush();
    // The binding is kept (as rejected), not deleted: the copies stay attributable to their owner and locked.
    expect(parseBinding(bindings.map.get(BINDING_KEY) ?? null)).toMatchObject({ owner_id: OIDC_OWNER, status: 'rejected' });

    // 4. Restart with a token that appeared outside an explicit sign-in: still rejected; a background 200 cannot lift it.
    tokens.map.set(ACCESS_TOKEN_KEY, 'tok-a2');
    const s3 = createSession(deps(bindings, () => new SubjectOidc(tokens), ok));
    expect(await s3.boot()).toBe('rejected');
    expect(await s3.verify()).toBe('rejected');
    expect(s3.getAccessContext().state).toBe('rejected');
  });
});

// --- DraftScreen: the mock is a test double --------------------------------------------------------------------------
const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const MOCK_NAME = 'the built-in test assistant (runs on our server; no third party)'; // app/proposers/ai.py
const draft = { ...version, id: 'v2', status: 'draft' as const, revision: 3 };

function draftRoutes(ai: AiStatus) {
  const get = (suffix: string) => (url: string, method: string) => method === 'GET' && url.endsWith(suffix);
  const list: { match: (u: string, m: string) => boolean; body: unknown }[] = [
    { match: get('/v1/meta/ai'), body: ai },
    { match: get('/versions/v2'), body: draft },
    { match: get('/versions/v2/validation'), body: validation({}) },
    { match: get('/versions/v2/diff'), body: { lines: [], changes: [] } },
    { match: get('/bookings'), body: [] },
    { match: get('/consents'), body: { ai_edit_proposals: true, share_profiles_with_ai: false } },
  ];
  mockFetch.mockImplementation(async (url: string, init: { method: string }) => {
    const r = list.find((x) => x.match(url, init.method));
    return r ? reply(r.body) : reply({ detail: { code: 'NOT_FOUND', message: 'nope' } }, 404);
  });
}

describe('DraftScreen with the mock provider', () => {
  beforeEach(() => mockFetch.mockReset());

  it('was BUG (fixed in review round): names the provider (the test double) next to the AI option, never presenting it as a real assistant', async () => {
    // /v1/meta/ai carries display_name for exactly this; ConsentScreen shows it, DraftScreen ignores it and labels the
    // option "AI assistant" and its output "AI suggestion" (src/screens/DraftScreen.tsx:229, :266).
    draftRoutes({ status: 'available', provider_id: 'mock', display_name: MOCK_NAME, message: null });
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByRole('radio', { name: 'AI assistant' })).toBeTruthy());
    expect(screen.queryByText(new RegExp('built-in test assistant'))).toBeTruthy();
  });
});
