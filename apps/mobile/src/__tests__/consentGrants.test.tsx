// WP-ARCH review round on the client: earlier (no longer current) AI permissions can be seen and withdrawn, also
// while AI is off; a stale AI suggestion's apply error is shown as the server's message; 401 only clears the token
// that was sent; development sign-in needs a development bundle; the delete-my-data dialog explains AI usage counts.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import * as SecureStore from 'expo-secure-store';

import { api, getAuthClient, resolveAppVariant, setAuthClient } from '../api/client';
import type { AiStatus, ConsentGrant, ConsentTexts, Proposal } from '../api/types';
import { ACCESS_TOKEN_KEY, authConfigError, DevAuthClient, type KeyValueStore, OidcAuthClient } from '../auth';
import { ConsentScreen } from '../screens/ConsentScreen';
import { DraftScreen } from '../screens/DraftScreen';
import { validation, version } from '../test-utils/fixtures';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;

const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });
type Route = { match: (url: string, method: string) => boolean; status?: number; body?: unknown };
function routes(list: Route[]) {
  mockFetch.mockImplementation(async (url: string, init: { method: string }) => {
    const r = list.find((x) => x.match(url, init.method));
    return r ? reply(r.body, r.status ?? 200) : reply({ detail: { code: 'NOT_FOUND', message: 'nope' } }, 404);
  });
}
const get = (suffix: string) => (url: string, method: string) => method === 'GET' && url.endsWith(suffix);
const calls = (method: string) => mockFetch.mock.calls.filter(([, init]) => init.method === method).map(([url]) => String(url));

const original = getAuthClient();
function memKv(): KeyValueStore {
  const map = new Map<string, string>();
  return { get: async (k) => map.get(k) ?? null, set: async (k, v) => void map.set(k, v), del: async (k) => void map.delete(k) };
}

beforeEach(async () => {
  mockFetch.mockReset();
  setAuthClient(new DevAuthClient('alice', memKv()));
  await SecureStore.deleteItemAsync(ACCESS_TOKEN_KEY);
});
afterAll(() => setAuthClient(original));

const OFF_TEXTS: ConsentTexts = {
  policy_version: 'p1',
  provider: null,
  available: false,
  message: 'AI assistant is turned off on this server. The rule-based editor still works.',
  scopes: {
    ai_edit_proposals: { text: null, sha256: null, available: false },
    share_profiles_with_ai: { text: null, sha256: null, available: false },
  },
};
const ON_TEXTS: ConsentTexts = {
  policy_version: 'p1',
  provider: { id: 'vendor-b', display_name: 'Vendor B' },
  available: true,
  message: null,
  scopes: {
    ai_edit_proposals: { text: 'Processed by Vendor B.', sha256: 'a'.repeat(64), available: true },
    share_profiles_with_ai: { text: 'Shared with Vendor B.', sha256: 'b'.repeat(64), available: true },
  },
};
const grant = (provider_id: string | null, current: boolean, scope = 'ai_edit_proposals'): ConsentGrant => ({
  scope,
  provider_id,
  policy_version: 'p1',
  granted_at: '2026-10-21T15:00:00+00:00',
  current,
});

function consentRoutes(texts: ConsentTexts, grants: () => ConsentGrant[] | 'fail', status = { ai_edit_proposals: false, share_profiles_with_ai: false }) {
  mockFetch.mockImplementation(async (url: string, init: { method: string }) => {
    if (init.method === 'GET' && url.endsWith('/v1/meta/consent-texts')) return reply(texts);
    if (init.method === 'GET' && url.endsWith('/v1/trips/t1/consents')) return reply(status);
    if (init.method === 'GET' && url.endsWith('/v1/trips/t1/consents/grants')) {
      const g = grants();
      return g === 'fail' ? reply({ detail: { code: 'HTTP_ERROR', message: 'boom' } }, 500) : reply(g);
    }
    if (init.method === 'DELETE' && url.endsWith('/v1/trips/t1/consents/ai_edit_proposals')) {
      return reply({ revoked: ['ai_edit_proposals', 'share_profiles_with_ai'] });
    }
    return reply({ detail: { code: 'NOT_FOUND', message: 'nope' } }, 404);
  });
}

describe('ConsentScreen: earlier AI permissions', () => {
  it.each([
    ['AI off', OFF_TEXTS],
    ['another provider running', ON_TEXTS],
  ])('lists grants that no longer count and withdraws them (%s)', async (_label, texts) => {
    let active: ConsentGrant[] = [grant('vendor-a', false), grant('vendor-a', false, 'share_profiles_with_ai'), grant(null, false)];
    consentRoutes(texts, () => active);
    render(<ConsentScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText('Earlier AI permissions')).toBeTruthy());
    expect(screen.getByText(/no longer uses: vendor-a, unnamed earlier provider\. They are not used now\./)).toBeTruthy();
    active = [];
    fireEvent.press(screen.getByRole('button', { name: 'Withdraw earlier AI permissions' }));
    await waitFor(() => expect(calls('DELETE')).toHaveLength(1));
    // The screen reloads after the DELETE; allow for a slow test machine.
    await waitFor(() => expect(screen.queryByText('Earlier AI permissions')).toBeNull(), { timeout: 5000 });
    expect(calls('DELETE')).toEqual([expect.stringMatching(/\/v1\/trips\/t1\/consents\/ai_edit_proposals$/)]);
  });

  it('shows nothing extra when every active grant is current', async () => {
    consentRoutes(ON_TEXTS, () => [grant('vendor-b', true)], { ai_edit_proposals: true, share_profiles_with_ai: false });
    render(<ConsentScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText('AI provider: Vendor B')).toBeTruthy());
    expect(screen.queryByText('Earlier AI permissions')).toBeNull();
    expect(screen.queryByText('Could not check for earlier AI permissions.')).toBeNull();
  });

  it('says so when earlier permissions cannot be checked, and the rest of the screen still works', async () => {
    consentRoutes(ON_TEXTS, () => 'fail');
    render(<ConsentScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText('Could not check for earlier AI permissions.')).toBeTruthy());
    expect(screen.queryByText('Earlier AI permissions')).toBeNull();
    expect(screen.getAllByRole('button', { name: 'Allow' })).toHaveLength(2);
  });
});

describe('DraftScreen: applying a stale AI suggestion', () => {
  const draft = { ...version, id: 'v2', status: 'draft' as const, revision: 3 };
  const AVAILABLE: AiStatus = { status: 'available', provider_id: 'vendor-b', display_name: 'Vendor B', message: null };
  const proposal: Proposal = {
    id: 'p1',
    proposer: 'mock_ai',
    model_id: 'model-a',
    input_text: 'skip Hoover Dam',
    ops: [{ op: 'remove_stop', stop_key: 'x' }],
    parse_status: 'parsed',
    messages: [],
    status: 'pending',
    preview: { diff: { lines: ['Removed Hoover Dam'], changes: [] }, validation: null, error: null },
  };
  const STALE = 'This suggestion was made by an AI assistant that is no longer active; ask again or edit manually.';

  it.each([
    [409, 'AI_PROPOSAL_STALE', STALE],
    [403, 'CONSENT_REQUIRED', "Grant 'ai_edit_proposals' before applying AI proposals"],
  ])('shows the server message for %s %s and keeps the draft usable', async (status, code, message) => {
    routes([
      { match: (url, method) => method === 'POST' && url.endsWith('/proposals'), status: 201, body: proposal },
      { match: (url, method) => method === 'POST' && url.endsWith('/proposals/p1/apply'), status, body: { detail: { code, message } } },
      { match: get('/v1/meta/ai'), body: AVAILABLE },
      { match: get('/versions/v2'), body: draft },
      { match: get('/versions/v2/validation'), body: validation({}) },
      { match: get('/versions/v2/diff'), body: { lines: [], changes: [] } },
      { match: get('/bookings'), body: [] },
      { match: get('/consents'), body: { ai_edit_proposals: true, share_profiles_with_ai: false } },
    ]);
    render(<DraftScreen tripId="t1" versionId="v2" />);
    await waitFor(() => expect(screen.getByLabelText('Describe the change you want')).toBeTruthy());
    fireEvent.press(screen.getByRole('radio', { name: 'AI assistant' }));
    fireEvent.changeText(screen.getByLabelText('Describe the change you want'), 'skip Hoover Dam');
    fireEvent.press(screen.getByRole('button', { name: 'Preview change' }));
    fireEvent.press(await screen.findByRole('button', { name: 'Apply to draft' }));
    await waitFor(() => expect(screen.getByText(message)).toBeTruthy());
    expect(screen.getByLabelText('Describe the change you want')).toBeTruthy();
  });
});

describe('401 clears only the token that was sent', () => {
  it('compare-and-delete in OidcAuthClient.onUnauthorized', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('current');
    await oidc.onUnauthorized({ Authorization: 'Bearer older' });
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBe('current');
    await oidc.onUnauthorized({});
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBe('current');
    await oidc.onUnauthorized({ Authorization: 'Bearer current' });
    expect(await SecureStore.getItemAsync(ACCESS_TOKEN_KEY)).toBeNull();
  });

  it('the API client passes the headers it actually sent', async () => {
    const oidc = new OidcAuthClient();
    await oidc.storeAccessToken('sent-token');
    const spy = jest.spyOn(oidc, 'onUnauthorized');
    setAuthClient(oidc);
    mockFetch.mockResolvedValueOnce(reply({ detail: { code: 'UNAUTHENTICATED', message: 'Sign in again' } }, 401));
    await expect(api.get('/v1/trips')).rejects.toMatchObject({ status: 401 });
    expect(spy).toHaveBeenCalledWith({ Authorization: 'Bearer sent-token' });
  });
});

describe('development sign-in needs a development bundle', () => {
  // Integration decision (ADR 0005 addendum): the __DEV__ rule from wp-arch/providers is enforced where main enforces
  // it, in resolveAppVariant: a release (non-__DEV__) bundle is the development variant only as an explicitly
  // flagged local test build (main 217476f), and production/preview builds cannot set that flag
  // (plugins/withReleaseAuthGuard.js). authConfigError then refuses dev auth for every other variant.
  it('refuses dev auth when __DEV__ is false even for a development variant', () => {
    const releaseVariant = resolveAppVariant('development', false, undefined);
    expect(releaseVariant).toBe('production');
    expect(authConfigError('dev', releaseVariant)).toMatch(/development sign-in/);
    expect(authConfigError('dev', resolveAppVariant('development', true, undefined))).toBeNull();
    expect(authConfigError('dev', 'production')).toMatch(/development sign-in/);
    expect(authConfigError('oidc', 'production')).toBeNull();
  });
});

describe('delete all my data', () => {
  it('says that AI usage counts are kept without a link to the account', async () => {
    const { Alert } = jest.requireActual<typeof import('react-native')>('react-native');
    const { TripListScreen } = jest.requireActual<typeof import('../screens/TripListScreen')>('../screens/TripListScreen');
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    routes([{ match: get('/v1/trips'), body: [] }]);
    render(<TripListScreen />);
    await screen.findByText('No trips yet.');
    // Let the screen's own device-storage loads settle (they update state after the trip list arrives).
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50));
    });
    fireEvent.press(screen.getByText('Delete all my data'));
    expect(alert).toHaveBeenCalledTimes(1);
    expect(alert.mock.calls[0][1]).toContain(
      'This cannot be undone. AI usage counts (no content) are kept without any link to your account.',
    );
    alert.mockRestore();
  });
});
