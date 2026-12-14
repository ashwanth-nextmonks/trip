// Adversarial QA for WP-ARCH on the client: auth client switching, 401 handling under concurrency, secure-store
// failures, DraftScreen offline behaviour and ConsentScreen with hostile provider names.
// Tests originally named "BUG: ..." encoded the behaviour QA believed correct and failed at the time; they were fixed
// in the WP-ARCH review round and renamed (assertions unchanged).
import { fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';

import { api, ApiError, DEV_USER, getAuthClient, OfflineError, setAuthClient } from '../api/client';
import type { AiStatus, ConsentTexts } from '../api/types';
import { ACCESS_TOKEN_KEY, type AuthClient, DevAuthClient, type KeyValueStore, OidcAuthClient } from '../auth';
import { getAccessContext } from '../auth/session';
import { ConsentScreen } from '../screens/ConsentScreen';
import { DraftScreen } from '../screens/DraftScreen';
import { validation, version } from '../test-utils/fixtures';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
const unauthorized = () => reply({ detail: { code: 'UNAUTHENTICATED', message: 'Sign in again' } }, 401);

type Route = { match: (url: string, method: string) => boolean; status?: number; body?: unknown; offline?: boolean };
function routes(list: Route[]) {
  mockFetch.mockImplementation(async (url: string, init: { method: string }) => {
    const r = list.find((x) => x.match(url, init.method));
    if (r?.offline) throw new TypeError('Network request failed');
    return r ? reply(r.body, r.status ?? 200) : reply({ detail: { code: 'NOT_FOUND', message: 'nope' } }, 404);
  });
}
const get = (suffix: string) => (url: string, method: string) => method === 'GET' && url.endsWith(suffix);
const headersOf = (i: number): Record<string, string> => mockFetch.mock.calls[i][1].headers;

// Integrated with main's single AuthClient (ADR 0004/0005): there is always a client (no null), the build default is
// restored between tests, and development clients use a private store so no stored dev user leaks between tests.
const original = getAuthClient();
function memKv(): KeyValueStore {
  const map = new Map<string, string>();
  return { get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}
const dev = (user: string) => new DevAuthClient(user, memKv());

beforeEach(async () => {
  mockFetch.mockReset();
  setAuthClient(original);
  await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY);
});
afterEach(() => jest.restoreAllMocks());
afterAll(() => setAuthClient(original));

describe('AuthClient switching', () => {
  it('each request uses the client installed at that moment and never mixes identities', async () => {
    mockFetch.mockImplementation(async () => reply([]));
    setAuthClient(dev('alice'));
    await api.get('/v1/trips');
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('tok-A');
    setAuthClient(oidc);
    await api.get('/v1/trips');
    setAuthClient(dev('bob'));
    await api.get('/v1/trips');
    setAuthClient(original); // the build's own client (development sign-in in tests)
    await api.get('/v1/trips');

    expect(headersOf(0)).toMatchObject({ 'X-Dev-User': 'alice' });
    expect(headersOf(0).Authorization).toBeUndefined();
    expect(headersOf(1)).toMatchObject({ Authorization: 'Bearer tok-A' });
    expect(headersOf(1)['X-Dev-User']).toBeUndefined();
    expect(headersOf(2)).toMatchObject({ 'X-Dev-User': 'bob' });
    expect(headersOf(2).Authorization).toBeUndefined();
    expect(headersOf(3)).toMatchObject({ 'X-Dev-User': DEV_USER });
    expect(getAuthClient().kind).toBe('dev');
  });

  it('a custom client cannot override Accept or inject an Idempotency-Key replay', async () => {
    const sneaky: AuthClient = {
      kind: 'oidc',
      headers: async () => ({ Authorization: 'Bearer t', Accept: 'text/html' }),
      signIn: async () => undefined,
      signOut: async () => undefined,
      onUnauthorized: async () => undefined,
    };
    setAuthClient(sneaky);
    mockFetch.mockResolvedValueOnce(reply({}));
    await api.post('/v1/trips/import-pilot-fixture');
    expect(headersOf(0).Accept).toBe('application/json');
    expect(headersOf(0)['Idempotency-Key']).toMatch(/^uuid-/);
  });
});

describe('401 handling', () => {
  it('concurrent 401s each surface as ApiError(401), clear the token, lock the session and do not crash', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('expired');
    const spy = jest.spyOn(oidc, 'onUnauthorized');
    setAuthClient(oidc);
    mockFetch.mockImplementation(async () => unauthorized());
    const results = await Promise.allSettled([api.get('/v1/trips'), api.get('/v1/trips/a'), api.get('/v1/meta/ai')]);
    for (const r of results) {
      expect(r.status).toBe('rejected');
      expect((r as PromiseRejectedResult).reason).toBeInstanceOf(ApiError);
      expect((r as PromiseRejectedResult).reason).toMatchObject({ status: 401, code: 'UNAUTHENTICATED' });
      expect(String((r as PromiseRejectedResult).reason.message)).not.toContain('expired');
    }
    // Main's handleUnauthorized clears only a credential that is still current, so later answers may find it gone.
    expect(spy.mock.calls.length).toBeGreaterThanOrEqual(1);
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBeNull();
    expect(getAccessContext().state).toBe('rejected');
    for (let i = 0; i < 3; i++) expect(headersOf(i).Authorization).toBe('Bearer expired');
  });

  it('a secure-store delete failure during 401 cleanup still surfaces the 401', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('expired');
    setAuthClient(oidc);
    jest.spyOn(SecureStore, 'deleteItemAsync').mockRejectedValue(new Error('keystore unavailable'));
    mockFetch.mockImplementation(async () => unauthorized());
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 401, code: 'UNAUTHENTICATED' });
  });

  it('a 401 for an old token does not delete a newer token stored while the request was in flight', async () => {
    // Severity: low today (signIn is not implemented), real once refresh/sign-in lands. onUnauthorized() deletes
    // whatever token is stored now, not the token that was rejected, so a fresh sign-in racing a stale request is
    // silently signed out again.
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('old-token');
    setAuthClient(oidc);
    let release: (v: unknown) => void = () => undefined;
    mockFetch.mockImplementationOnce(() => new Promise((resolve) => (release = resolve)));
    const pending = api.get('/v1/trips').catch((e: unknown) => e);
    await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(1));
    expect(headersOf(0).Authorization).toBe('Bearer old-token');
    await oidc.storeAccessToken('new-token'); // user signed in again meanwhile
    release(unauthorized());
    expect(await pending).toMatchObject({ status: 401 });
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBe('new-token');
  });
});

describe('secure-store read failure', () => {
  // Integration decision (main's send, ADR 0004): an unreadable credential is sent as NO identity, never a guessed
  // one; the server's 401 for it cannot be matched to the current credential, so it is not an authoritative
  // rejection: the session is not locked and the stored token is kept (a transient keystore error is not a sign-out).
  it('sends no identity, surfaces the 401 and neither locks the session nor deletes the token', async () => {
    await new OidcAuthClient().storeAccessToken('tok');
    setAuthClient(new OidcAuthClient()); // a cold start: nothing read into memory yet
    const read = jest.spyOn(SecureStore, 'getItemAsync').mockRejectedValue(new Error('User interaction is not allowed.'));
    mockFetch.mockImplementation(async () => unauthorized());
    const err = await api.get('/v1/trips').catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err).not.toBeInstanceOf(OfflineError); // not misreported as "no connection"
    expect(headersOf(0).Authorization).toBeUndefined();
    expect(headersOf(0)['X-Dev-User']).toBeUndefined();
    expect(getAccessContext().state).toBe('verified');
    read.mockRestore();
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBe('tok');
  });

  it('a screen whose loader hits the failure shows an error and stays mounted', async () => {
    setAuthClient(new OidcAuthClient());
    jest.spyOn(SecureStore, 'getItemAsync').mockRejectedValue(new Error('User interaction is not allowed.'));
    mockFetch.mockImplementation(async () => unauthorized());
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getAllByText('Sign in again').length).toBeGreaterThan(0));
    expect(getAccessContext().state).toBe('verified');
  });
});

const draft = { ...version, id: 'v2', status: 'draft' as const, revision: 3 };
const AVAILABLE: AiStatus = { status: 'available', provider_id: 'mock', display_name: 'Mock', message: null };
function draftRoutes(extra: Route[] = [], aiRoute: Partial<Route> = { body: AVAILABLE }) {
  routes([
    ...extra,
    { match: get('/v1/meta/ai'), ...aiRoute },
    { match: get('/versions/v2'), body: draft },
    { match: get('/versions/v2/validation'), body: validation({}) },
    { match: get('/versions/v2/diff'), body: { lines: [], changes: [] } },
    { match: get('/bookings'), body: [] },
    { match: get('/consents'), body: { ai_edit_proposals: true, share_profiles_with_ai: false } },
  ]);
}
const OFFLINE_TEXT = 'Cannot reach the trip server. Check your connection and EXPO_PUBLIC_API_URL.';

describe('DraftScreen offline', () => {
  beforeEach(() => setAuthClient(dev('alice')));

  it('when only the AI status request fails at the network level, the rule editor stays usable', async () => {
    draftRoutes([], { offline: true });
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByText(/AI status unknown/)).toBeTruthy());
    expect(screen.getByRole('radio', { name: 'AI assistant' }).props.accessibilityState.disabled).toBe(true);
    expect(screen.getByRole('radio', { name: 'Rule-based (no AI)' }).props.accessibilityState.selected).toBe(true);
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Horseshoe Bend');
    expect(screen.getByRole('button', { name: 'Preview change' }).props.accessibilityState.disabled).toBe(false);
  });

  it('going offline after load keeps the typed text and the rule editor, and reports the connection', async () => {
    draftRoutes([{ match: (url, method) => method === 'POST' && url.endsWith('/proposals'), offline: true }]);
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByLabelText('Describe the change you want')).toBeTruthy());
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Horseshoe Bend');
    fireEvent.press(screen.getByRole('button', { name: 'Preview change' }));
    await waitFor(() => expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy());
    expect(screen.getByLabelText('Describe the change you want').props.value).toBe('skip Horseshoe Bend');
    expect(screen.getByRole('radio', { name: 'Rule-based (no AI)' }).props.accessibilityState.selected).toBe(true);
    expect(screen.getByRole('radio', { name: 'AI assistant' }).props.accessibilityState.disabled).toBe(false); // not an AI refusal
    const post = mockFetch.mock.calls.find(([, init]) => init.method === 'POST');
    expect(JSON.parse(post![1].body)).toMatchObject({ proposer: 'rule' });
  });

  it('an AI request that fails offline falls back to neither silent rule parsing nor a crash', async () => {
    draftRoutes([{ match: (url, method) => method === 'POST' && url.endsWith('/proposals'), offline: true }]);
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByRole('radio', { name: 'AI assistant' })).toBeTruthy());
    fireEvent.press(screen.getByRole('radio', { name: 'AI assistant' }));
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Hoover Dam');
    fireEvent.press(screen.getByRole('button', { name: 'Preview change' }));
    await waitFor(() => expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy());
    const posts = mockFetch.mock.calls.filter(([, init]) => init.method === 'POST');
    expect(posts).toHaveLength(1); // no automatic retry under a different proposer
    expect(JSON.parse(posts[0][1].body)).toMatchObject({ proposer: 'ai' });
  });

  it('fully offline on first load shows the connection message instead of crashing', async () => {
    mockFetch.mockImplementation(async () => {
      throw new TypeError('Network request failed');
    });
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByText(OFFLINE_TEXT)).toBeTruthy());
  });
});

const consentTexts = (name: string): ConsentTexts => ({
  policy_version: 'p1',
  provider: { id: 'vendor', display_name: name },
  available: true,
  message: null,
  scopes: {
    ai_edit_proposals: { text: `Processed by ${name}.`, sha256: 'a'.repeat(64), available: true },
    share_profiles_with_ai: { text: `Shared with ${name}.`, sha256: 'b'.repeat(64), available: true },
  },
});

describe('ConsentScreen with hostile provider names', () => {
  beforeEach(() => setAuthClient(dev('alice')));

  it.each([
    ['markup', '<script>alert(1)</script><b>Evil</b> & "Co"'],
    ['very long', 'Vendor '.repeat(2000).trim()],
    ['bidi/zero-width', 'Good‮liveE​ Inc'],
  ])('renders a %s display name literally and keeps consent usable', async (_label, name) => {
    routes([
      { match: get('/v1/meta/consent-texts'), body: consentTexts(name) },
      { match: get('/v1/trips/t1/consents'), body: { ai_edit_proposals: false, share_profiles_with_ai: false } },
      { match: (url, method) => method === 'POST' && url.endsWith('/consents'), status: 201, body: {} },
    ]);
    render(<ConsentScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(`AI provider: ${name}`)).toBeTruthy());
    expect(screen.getByText(`Processed by ${name}.`)).toBeTruthy();
    const allow = screen.getAllByRole('button', { name: 'Allow' });
    expect(allow).toHaveLength(2);
    fireEvent.press(allow[0]);
    await waitFor(() => expect(mockFetch.mock.calls.some(([, init]) => init.method === 'POST')).toBe(true));
    const post = mockFetch.mock.calls.find(([, init]) => init.method === 'POST')!;
    expect(JSON.parse(post[1].body)).toMatchObject({ scope: 'ai_edit_proposals', consent_text_sha256: 'a'.repeat(64) });
  });
});
