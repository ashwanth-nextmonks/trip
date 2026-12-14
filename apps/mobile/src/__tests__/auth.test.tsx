import { fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';

import { api, clientConfigError, DEV_USER, getAuthClient, SessionLockedError, setAuthClient } from '../api/client';
import type { AiStatus, ConsentTexts } from '../api/types';
import { ACCESS_TOKEN_KEY, AuthError, authConfigError, createAuthClient, DevAuthClient, NoAuthClient, OidcAuthClient, type KeyValueStore } from '../auth';
import { getAccessContext } from '../auth/session';
import { ConsentScreen } from '../screens/ConsentScreen';
import { DraftScreen } from '../screens/DraftScreen';
import { validation, version } from '../test-utils/fixtures';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

type Route = { match: (url: string, method: string) => boolean; status?: number; body: unknown };
/** Answer each request from the first matching route; anything else is a 404. */
function routes(list: Route[]) {
  mockFetch.mockImplementation(async (url: string, init: { method: string }) => {
    const r = list.find((x) => x.match(url, init.method));
    return r ? reply(r.body, r.status ?? 200) : reply({ detail: { code: 'NOT_FOUND', message: 'nope' } }, 404);
  });
}
const get = (suffix: string) => (url: string, method: string) => method === 'GET' && url.endsWith(suffix);

const original = getAuthClient();
function memKv(): KeyValueStore {
  const map = new Map<string, string>();
  return { get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

beforeEach(async () => {
  mockFetch.mockReset();
  setAuthClient(original);
  await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY);
});
afterAll(() => setAuthClient(original));

describe('auth clients', () => {
  it('DevAuthClient sends the development identity exactly as before', async () => {
    expect(await new DevAuthClient(DEV_USER, memKv()).headers()).toEqual({ 'X-Dev-User': DEV_USER });
    setAuthClient(new DevAuthClient('alice', memKv()));
    mockFetch.mockResolvedValueOnce(reply([]));
    await api.get('/v1/trips');
    const headers = mockFetch.mock.calls[0][1].headers;
    expect(headers['X-Dev-User']).toBe('alice');
    expect(headers.Authorization).toBeUndefined();
  });

  it('OidcAuthClient sends the stored bearer token and never the dev identity', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('tok-123');
    setAuthClient(oidc);
    mockFetch.mockResolvedValueOnce(reply([]));
    await api.get('/v1/trips');
    const headers = mockFetch.mock.calls[0][1].headers;
    expect(headers.Authorization).toBe('Bearer tok-123');
    expect(headers['X-Dev-User']).toBeUndefined();
  });

  it('OidcAuthClient uses device-only secure storage', async () => {
    const setItem = jest.spyOn(SecureStore, 'setItemAsync');
    await new OidcAuthClient().storeAccessToken('tok-xyz');
    expect(setItem).toHaveBeenCalledWith(ACCESS_TOKEN_KEY, 'tok-xyz', {
      keychainAccessible: SecureStore.WHEN_UNLOCKED_THIS_DEVICE_ONLY,
    });
    setItem.mockRestore();
  });

  it('OidcAuthClient omits Authorization when there is no token', async () => {
    setAuthClient(new OidcAuthClient());
    mockFetch.mockResolvedValueOnce(reply([]));
    await api.get('/v1/trips');
    const headers = mockFetch.mock.calls[0][1].headers;
    expect(headers.Authorization).toBeUndefined();
    expect(headers['X-Dev-User']).toBeUndefined();
  });

  it('a 401 clears the stored token, locks the session and still surfaces the server error', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('expired-token');
    setAuthClient(oidc);
    mockFetch.mockResolvedValueOnce(reply({ detail: { code: 'UNAUTHENTICATED', message: 'Sign in again' } }, 401));
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 401, code: 'UNAUTHENTICATED' });
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBeNull();
    expect(getAccessContext().state).toBe('rejected');
    // Integrated with the offline session (ADR 0004): after a rejection nothing private is sent until a sign-in.
    await expect(api.get('/v1/trips')).rejects.toBeInstanceOf(SessionLockedError);
    expect(mockFetch).toHaveBeenCalledTimes(1);
  });

  it('a 401 for an older token keeps the newer one (compare-and-delete)', async () => {
    const oidc = new OidcAuthClient(memKv());
    await oidc.storeAccessToken('new-token');
    await oidc.onUnauthorized({ Authorization: 'Bearer old-token' });
    expect(await oidc.headers()).toEqual({ Authorization: 'Bearer new-token' });
    await oidc.onUnauthorized({ Authorization: 'Bearer new-token' });
    expect(await oidc.headers()).toEqual({});
    expect(oidc.peekHeaders()).toEqual({});
  });

  it('OidcAuthClient never predicts the next identity and has no cold-start subject', async () => {
    const oidc = new OidcAuthClient(memKv());
    expect(oidc.peekHeaders()).toBeNull(); // unknown until read
    await oidc.storeAccessToken('tok');
    expect(oidc.peekNextHeaders()).toBeNull(); // the identity provider decides: the session locks before a switch
    expect(await oidc.credentialSubject()).toBeNull(); // a cold start restores no binding until /v1/session answers
  });

  it('signOut clears the token', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('tok');
    await oidc.signOut();
    expect(await oidc.headers()).toEqual({});
  });

  it('signIn is not available until a provider is configured', async () => {
    const err = await new OidcAuthClient().signIn().catch((e: unknown) => e);
    expect(err).toBeInstanceOf(AuthError);
    expect(err).toMatchObject({ code: 'AUTH_PROVIDER_NOT_CONFIGURED' });
  });
});

describe('release builds never send the development identity', () => {
  it('rejects dev auth outside development and unknown modes everywhere', () => {
    for (const variant of ['preview', 'production']) {
      expect(authConfigError('dev', variant)).toMatch(/development sign-in/);
      expect(authConfigError('oidc', variant)).toBeNull();
    }
    expect(authConfigError('dev', 'development')).toBeNull();
    expect(authConfigError('saml', 'development')).toMatch(/unknown sign-in mode/);
    expect(authConfigError('', 'production')).toBeNull(); // unset: the variant decides (NoAuthClient)
    expect(clientConfigError('production', 'dev')).not.toBeNull(); // with no https URL, or with dev auth
  });

  it('createAuthClient is the one factory: development sign-in only in the development variant', () => {
    expect(createAuthClient('development', 'alice', '')).toBeInstanceOf(DevAuthClient);
    expect(createAuthClient('development', 'alice', 'dev')).toBeInstanceOf(DevAuthClient);
    for (const variant of ['preview', 'production']) {
      expect(createAuthClient(variant, 'alice', '')).toBeInstanceOf(NoAuthClient);
      expect(createAuthClient(variant, 'alice', 'dev')).toBeInstanceOf(NoAuthClient);
      expect(createAuthClient(variant, 'alice', 'oidc')).toBeInstanceOf(OidcAuthClient);
    }
    expect(createAuthClient('development', 'alice', 'saml')).toBeInstanceOf(NoAuthClient);
  });

  it('a production build with dev auth fails closed before any request', async () => {
    const saved = { ...process.env };
    process.env.EXPO_PUBLIC_APP_VARIANT = 'production';
    process.env.EXPO_PUBLIC_API_URL = 'https://api.example.invalid';
    process.env.EXPO_PUBLIC_AUTH_MODE = 'dev';
    try {
      let isolated: typeof import('../api/client') | undefined;
      jest.isolateModules(() => {
        // A fresh module reads the build variables set above (dynamic import() needs VM modules under jest).
        // eslint-disable-next-line @typescript-eslint/no-require-imports
        isolated = require('../api/client');
      });
      const client = isolated!;
      expect(client.APP_VARIANT).toBe('production');
      expect(client.apiConfigError()).toBeNull(); // the URL is fine: auth alone makes this a misconfiguration
      const err = await client.api.get('/v1/trips').catch((e: unknown) => e);
      expect(err).toMatchObject({ status: 0, code: 'CLIENT_MISCONFIGURED' });
      expect((err as Error).message).toMatch(/development sign-in/);
      expect(mockFetch).not.toHaveBeenCalled();
    } finally {
      process.env = saved;
    }
  });
});

const PROVIDER = 'Mock AI (test double)';
const texts = (on: boolean): ConsentTexts =>
  on
    ? {
        policy_version: 'p1',
        provider: { id: 'mock', display_name: PROVIDER },
        available: true,
        message: null,
        scopes: {
          ai_edit_proposals: { text: `Send your itinerary to ${PROVIDER}.`, sha256: 'a'.repeat(64), available: true },
          share_profiles_with_ai: { text: `Share needs with ${PROVIDER}.`, sha256: 'b'.repeat(64), available: true },
        },
      }
    : {
        policy_version: 'p1',
        provider: null,
        available: false,
        message: 'AI assistant is turned off on this server. The rule-based editor still works.',
        scopes: {
          ai_edit_proposals: { text: null, sha256: null, available: false },
          share_profiles_with_ai: { text: null, sha256: null, available: false },
        },
      };

describe('ConsentScreen', () => {
  it('names the provider the consent is for', async () => {
    routes([
      { match: get('/v1/meta/consent-texts'), body: texts(true) },
      { match: get('/v1/trips/t1/consents'), body: { ai_edit_proposals: false, share_profiles_with_ai: false } },
    ]);
    render(<ConsentScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(`AI provider: ${PROVIDER}`)).toBeTruthy());
    expect(screen.getAllByRole('button', { name: 'Allow' })).toHaveLength(2);
    expect(screen.queryByText(/turned off on this server/)).toBeNull();
  });

  it('shows the AI-off banner, no Allow buttons and no invented text when the server has no provider', async () => {
    routes([
      { match: get('/v1/meta/consent-texts'), body: texts(false) },
      { match: get('/v1/trips/t1/consents'), body: { ai_edit_proposals: true, share_profiles_with_ai: false } },
    ]);
    render(<ConsentScreen tripId="t1" />);
    await waitFor(() =>
      expect(
        screen.getByText('AI assistant is turned off on this server. The rule-based editor still works.'),
      ).toBeTruthy(),
    );
    expect(screen.queryByRole('button', { name: 'Allow' })).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Revoke' })).toHaveLength(1); // an existing grant can still be withdrawn
    expect(screen.queryByText(/AI provider:/)).toBeNull();
    expect(screen.getAllByText('Consent text not available while the AI assistant is off.')).toHaveLength(2);
  });
});

const draft = { ...version, id: 'v2', status: 'draft' as const, revision: 3 };
function draftRoutes(ai: AiStatus | 'fail', extra: Route[] = []) {
  routes([
    ...extra,
    { match: get('/v1/meta/ai'), status: ai === 'fail' ? 500 : 200, body: ai === 'fail' ? null : ai },
    { match: get('/versions/v2'), body: draft },
    { match: get('/versions/v2/validation'), body: validation({}) },
    { match: get('/versions/v2/diff'), body: { lines: [], changes: [] } },
    { match: get('/bookings'), body: [] },
    { match: get('/consents'), body: { ai_edit_proposals: true, share_profiles_with_ai: false } },
  ]);
}
const aiRadio = () => screen.getByRole('radio', { name: 'AI assistant' });

describe('DraftScreen AI availability', () => {
  it.each([
    ['disabled', 'AI assistant is turned off on this server. The rule-based editor still works.'],
    ['budget_exhausted', 'The AI assistant has reached its usage limit for this month. The rule-based editor still works.'],
  ] as const)('disables the AI option when the server says %s', async (status, message) => {
    draftRoutes({ status, provider_id: null, display_name: null, message });
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(aiRadio()).toBeTruthy());
    expect(aiRadio().props.accessibilityState).toMatchObject({ disabled: true, selected: false });
    expect(screen.getByText(message)).toBeTruthy();
    fireEvent.press(aiRadio());
    expect(screen.getByRole('radio', { name: 'Rule-based (no AI)' }).props.accessibilityState.selected).toBe(true);
    // The rule editor still works.
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Horseshoe Bend');
    expect(screen.getByRole('button', { name: 'Preview change' }).props.accessibilityState.disabled).toBe(false);
  });

  it('uses a fixed fallback when the server gives no message', async () => {
    draftRoutes({ status: 'budget_exhausted', provider_id: 'mock', display_name: PROVIDER, message: null });
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByText(/reached its usage limit for this month/)).toBeTruthy());
    expect(aiRadio().props.accessibilityState.disabled).toBe(true);
  });

  it('treats an unreadable AI status as unknown without blocking the rule editor', async () => {
    draftRoutes('fail');
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByText(/AI status unknown/)).toBeTruthy());
    expect(aiRadio().props.accessibilityState.disabled).toBe(true);
    expect(screen.getByText('Stops')).toBeTruthy();
  });

  it('shows the rate-limit wait on 429 and returns to the rule editor', async () => {
    draftRoutes({ status: 'available', provider_id: 'mock', display_name: PROVIDER, message: null }, [
      {
        match: (url, method) => method === 'POST' && url.endsWith('/proposals'),
        status: 429,
        body: { detail: { code: 'AI_RATE_LIMITED', message: 'Too many AI requests.', retry_after_s: 42 } },
      },
    ]);
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(aiRadio()).toBeTruthy());
    expect(aiRadio().props.accessibilityState.disabled).toBe(false);
    fireEvent.press(aiRadio());
    expect(aiRadio().props.accessibilityState.selected).toBe(true);
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Hoover Dam');
    fireEvent.press(screen.getByRole('button', { name: 'Preview change' }));
    await waitFor(() => expect(screen.getByText('Too many AI requests; try again in 42 seconds.')).toBeTruthy());
    const post = mockFetch.mock.calls.find(([, init]) => init.method === 'POST');
    expect(JSON.parse(post![1].body)).toMatchObject({ proposer: 'ai', text: 'skip Hoover Dam' });
    expect(screen.getByRole('radio', { name: 'Rule-based (no AI)' }).props.accessibilityState.selected).toBe(true);
    expect(aiRadio().props.accessibilityState.disabled).toBe(false); // a rate limit is temporary
  });

  it('on 503 budget_exhausted shows the server message and turns the AI option off', async () => {
    const message = 'The AI assistant has reached its usage limit for this month. The rule-based editor still works.';
    draftRoutes({ status: 'available', provider_id: 'mock', display_name: PROVIDER, message: null }, [
      {
        match: (url, method) => method === 'POST' && url.endsWith('/proposals'),
        status: 503,
        body: { detail: { code: 'AI_PROPOSER_UNAVAILABLE', reason: 'budget_exhausted', message } },
      },
    ]);
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(aiRadio()).toBeTruthy());
    fireEvent.press(aiRadio());
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Hoover Dam');
    fireEvent.press(screen.getByRole('button', { name: 'Preview change' }));
    await waitFor(() => expect(aiRadio().props.accessibilityState.disabled).toBe(true));
    expect(screen.getAllByText(message).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole('radio', { name: 'Rule-based (no AI)' }).props.accessibilityState.selected).toBe(true);
  });
});

describe('account deletion', () => {
  it('"Delete all my data" also drops the stored sign-in token', async () => {
    const { Alert } = jest.requireActual<typeof import('react-native')>('react-native');
    const { TripListScreen } = jest.requireActual<typeof import('../screens/TripListScreen')>('../screens/TripListScreen');
    const alert = jest.spyOn(Alert, 'alert').mockImplementation((_title, _msg, buttons) => {
      void buttons?.find((b) => b.style === 'destructive')?.onPress?.();
    });
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('tok-gone');
    setAuthClient(oidc);
    routes([
      { match: get('/v1/trips'), body: [] },
      { match: (url, method) => method === 'DELETE' && url.endsWith('/v1/me'), status: 200, body: { deleted: true } },
    ]);
    render(<TripListScreen />);
    fireEvent.press(await screen.findByText('Delete all my data'));
    await waitFor(async () => expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBeNull());
    expect(mockFetch.mock.calls.some(([url, init]) => init.method === 'DELETE' && String(url).endsWith('/v1/me'))).toBe(true);
    alert.mockRestore();
  });
});
