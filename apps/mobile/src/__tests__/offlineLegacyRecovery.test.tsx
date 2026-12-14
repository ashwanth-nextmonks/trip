/**
 * WP-OFFLINE-GAPS slice 6 (policy I): a legacy copy (any NULL identity field) stays locked and is recovered only by
 * an explicit user action, while verified, through a server-verified package match, without being decrypted first.
 * Synthetic data only; Jest simulation, not device evidence.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';

import { ApiError, OfflineError, getAuthClient, setAuthClient } from '../api/client';
import type { AuthClient } from '../auth';
import { getAccessContext, session } from '../auth/session';
import { RECOVERY_FAILED_TEXT } from '../components/LockedCopyCard';
import * as offline from '../offline';
import * as crypto from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { downloadPackage, listCopies, loadOfflineTrip, recoverLegacyPackage } from '../offline/package';
import type { CopyIdentity, Manifest } from '../offline/types';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, TRIP, fakeIo, parts } from '../test-utils/offline';
import { downloadAs, setTestAccess, testBinding } from '../test-utils/session';

jest.unmock('expo-router');

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const TITLE = 'vegas-pilot-2026';
const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

const ALL_NULL: CopyIdentity = { api_base_url: null, owner_id: null, server_instance_id: null };

/** A copy saved by an earlier build: same content as the server's package "a", identity fields NULL (or partly known). */
async function seedLegacy(nulls: Partial<CopyIdentity> = ALL_NULL): Promise<Manifest> {
  const io = fakeIo('a', TRIP);
  await downloadPackage(mem, io, TRIP);
  for (const r of mem.rows.values()) Object.assign(r, nulls);
  return io.current.manifest;
}
const rowsJson = () => JSON.stringify([...mem.rows.values()]);
const keyFetches = () => mockFetch.mock.calls.map((c) => new URL(String(c[0])).pathname).filter((p) => p.includes('/offline-package'));

beforeEach(async () => {
  mockFetch.mockReset();
  mockFetch.mockImplementation(() => new Promise(() => {}));
  await offline.removeAllOfflineData();
});
afterEach(async () => {
  jest.restoreAllMocks();
  setTestAccess('verified');
  await act(async () => offline.removeAllOfflineData());
});

describe('recoverLegacyPackage', () => {
  it('the same package binds the verified identity WITHOUT decrypting anything before binding', async () => {
    const manifest = await seedLegacy();
    expect(await listCopies(mem)).toEqual([expect.objectContaining({ kind: 'locked', unknownOrigin: true })]);
    const open = jest.spyOn(crypto, 'open');
    let opensAtBind = -1;
    const bind = mem.bindLegacyIdentity;
    jest.spyOn(mem, 'bindLegacyIdentity').mockImplementation(async (...args) => {
      opensAtBind = open.mock.calls.length;
      return bind(...args);
    });
    const res = await recoverLegacyPackage(mem, TRIP, async () => manifest);
    expect(res).toEqual({ status: 'recovered' });
    expect(opensAtBind).toBe(0);
    const b = testBinding();
    expect([...mem.rows.values()][0]).toMatchObject({ api_base_url: b.api_base_url, owner_id: b.owner_id, server_instance_id: INSTANCE });
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('a partly known legacy row (URL and owner known and equal, instance NULL) is completed, not changed', async () => {
    const manifest = await seedLegacy({ server_instance_id: null });
    expect(await recoverLegacyPackage(mem, TRIP, async () => manifest)).toEqual({ status: 'recovered' });
    expect([...mem.rows.values()][0].server_instance_id).toBe(INSTANCE);
  });

  it('a manifest without a server instance id still matches by package (the binding supplies the instance)', async () => {
    const manifest = await seedLegacy();
    const { server_instance_id: _drop, ...noInstance } = manifest;
    expect(await recoverLegacyPackage(mem, TRIP, async () => noInstance)).toEqual({ status: 'recovered' });
  });

  it('a different package (content changed on the server since) stays locked; nothing decrypted or written', async () => {
    await seedLegacy();
    const before = rowsJson();
    const open = jest.spyOn(crypto, 'open');
    const res = await recoverLegacyPackage(mem, TRIP, async () => parts('b', TRIP).manifest);
    expect(res).toEqual({ status: 'not_recovered', reason: 'package_mismatch' });
    expect(rowsJson()).toBe(before);
    expect(open).not.toHaveBeenCalled();
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
  });

  it('a manifest naming another trip or another server instance does not bind', async () => {
    const manifest = await seedLegacy();
    const before = rowsJson();
    expect(await recoverLegacyPackage(mem, TRIP, async () => ({ ...manifest, trip_id: 'other-trip' }))).toEqual({
      status: 'not_recovered',
      reason: 'invalid_manifest',
    });
    expect(await recoverLegacyPackage(mem, TRIP, async () => ({ ...manifest, server_instance_id: 'inst-other' }))).toEqual({
      status: 'not_recovered',
      reason: 'server_mismatch',
    });
    expect(rowsJson()).toBe(before);
  });

  it('another owner’s non-null owner is never overwritten (no request is even made)', async () => {
    const manifest = await seedLegacy({ owner_id: 'owner-b', server_instance_id: null });
    const before = rowsJson();
    const getManifest = jest.fn(async () => manifest);
    expect(await recoverLegacyPackage(mem, TRIP, getManifest)).toEqual({ status: 'not_recovered', reason: 'not_recoverable' });
    expect(getManifest).not.toHaveBeenCalled();
    expect(rowsJson()).toBe(before);
    expect((await listCopies(mem))[0]).not.toHaveProperty('unknownOrigin');
    // and the store itself refuses it, even if asked directly
    const b = testBinding();
    const id = { api_base_url: b.api_base_url, owner_id: b.owner_id, server_instance_id: b.server_instance_id };
    expect(await mem.bindLegacyIdentity(TRIP, manifest.package_id, id)).toBe(false);
    expect([...mem.rows.values()][0].owner_id).toBe('owner-b');
  });

  it('a copy that is already readable, or absent, is not "recovered"', async () => {
    const getManifest = jest.fn(async () => parts('a', TRIP).manifest);
    expect(await recoverLegacyPackage(mem, TRIP, getManifest)).toEqual({ status: 'not_recovered', reason: 'not_recoverable' });
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    expect(await recoverLegacyPackage(mem, TRIP, getManifest)).toEqual({ status: 'not_recovered', reason: 'not_recoverable' });
    expect(getManifest).not.toHaveBeenCalled();
  });

  it.each(['offline_trusted', 'none', 'signed_out', 'rejected'] as const)('only while verified: %s makes no request', async (state) => {
    const manifest = await seedLegacy();
    setTestAccess(state);
    const getManifest = jest.fn(async () => manifest);
    expect(await recoverLegacyPackage(mem, TRIP, getManifest)).toEqual({ status: 'not_recovered', reason: 'not_verified' });
    expect(getManifest).not.toHaveBeenCalled();
  });

  it.each([
    ['404', () => Promise.reject(new ApiError(404, 'TRIP_NOT_FOUND', 'x')), 'not_found'],
    ['network error', () => Promise.reject(new OfflineError('Network request failed')), 'unreachable'],
    ['5xx', () => Promise.reject(new ApiError(502, 'HTTP_ERROR', 'x')), 'server_error'],
    ['malformed', async () => ({ nope: true }), 'invalid_manifest'],
  ] as const)('%s leaves the copy untouched and locked', async (_n, impl, reason) => {
    await seedLegacy();
    const before = rowsJson();
    expect(await recoverLegacyPackage(mem, TRIP, impl as () => Promise<unknown>)).toEqual({ status: 'not_recovered', reason });
    expect(rowsJson()).toBe(before);
    expect(getAccessContext().state).toBe('verified');
  });

  it('a timeout leaves the copy untouched', async () => {
    await seedLegacy();
    const before = rowsJson();
    expect(await recoverLegacyPackage(mem, TRIP, () => new Promise(() => {}), 20)).toEqual({ status: 'not_recovered', reason: 'unreachable' });
    expect(rowsJson()).toBe(before);
  });

  it.each([401, 403])('%i rejects the session and leaves the copy untouched', async (status) => {
    await seedLegacy();
    const before = rowsJson();
    expect(await recoverLegacyPackage(mem, TRIP, () => Promise.reject(new ApiError(status, 'UNAUTHENTICATED', 'x')))).toEqual({
      status: 'not_recovered',
      reason: 'unauthorized',
    });
    expect(getAccessContext().state).toBe('rejected');
    expect(rowsJson()).toBe(before);
  });

  it.each([
    ['another owner signs in', () => setTestAccess('verified', testBinding({ owner_id: 'owner-b' }))],
    ['sign-out', () => setTestAccess('signed_out')],
    ['same owner as a new generation', () => setTestAccess('verified')],
  ])('a generation change mid-recovery (%s) aborts without binding', async (_n, change) => {
    const manifest = await seedLegacy();
    const before = rowsJson();
    const res = await recoverLegacyPackage(mem, TRIP, async () => {
      change();
      return manifest;
    });
    expect(res).toEqual({ status: 'not_recovered', reason: 'identity_changed' });
    expect(rowsJson()).toBe(before);
  });

  it('runs under the per-trip lock: a concurrent download makes it BUSY, not racing', async () => {
    const manifest = await seedLegacy();
    const io = fakeIo('a', TRIP);
    let release!: () => void;
    io.getManifest = () => new Promise((r) => (release = () => r(manifest)));
    const dl = downloadPackage(mem, io, TRIP).catch((e) => e);
    expect(await recoverLegacyPackage(mem, TRIP, async () => manifest)).toEqual({ status: 'not_recovered', reason: 'busy' });
    release();
    expect(await dl).toMatchObject({ code: 'LOCKED' }); // the download itself refuses the legacy copy
  });
});

describe('legacy copies are never adopted on sign-in alone', () => {
  let original: AuthClient;
  beforeEach(() => {
    original = getAuthClient();
    setAuthClient({ kind: 'dev', headers: async () => ({ 'X-Dev-User': 'dev-traveler' }), signIn: async () => undefined, signOut: async () => undefined, onUnauthorized: async () => undefined });
  });
  afterEach(() => setAuthClient(original));

  it('signing in and verifying as the owner keeps the legacy copy locked and asks the server nothing about it', async () => {
    await seedLegacy();
    const before = rowsJson();
    setTestAccess('signed_out');
    mockFetch.mockImplementation(async (url: string) =>
      new URL(String(url)).pathname === '/v1/session' ? reply({ owner_id: 'dev-traveler', server_instance_id: INSTANCE, auth_mode: 'dev' }) : new Promise(() => {}),
    );
    expect(await session.signIn()).toBe('verified');
    expect(rowsJson()).toBe(before);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
    expect(keyFetches()).toEqual([]);
  });
});

describe('"Check if this copy is mine" on the trip list', () => {
  const renderList = () => renderRouter({ _layout: () => <Stack />, index: TripListScreen }, { initialUrl: '/' });
  const settle = async () => {
    for (let i = 0; i < 6; i++) await act(async () => {});
  };
  const serve = (manifest: unknown, status = 200) =>
    mockFetch.mockImplementation(async (url: string) => {
      const path = new URL(String(url)).pathname;
      if (path === '/v1/trips') return reply([]);
      if (path.endsWith('/offline-package')) return reply(manifest, status);
      return new Promise(() => {});
    });

  it('is offered only for a legacy copy while verified, and is never pressed for the user', async () => {
    const manifest = await seedLegacy();
    serve(manifest);
    renderList();
    await waitFor(() => expect(screen.getByRole('button', { name: 'Check if locked offline copy 1 is mine' })).toBeTruthy());
    await settle();
    expect(keyFetches()).toEqual([]); // nothing happens automatically
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('locked');
  });

  it.each(['offline_trusted', 'signed_out'] as const)('is not offered while %s', async (state) => {
    await seedLegacy();
    setTestAccess(state);
    serve({});
    renderList();
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(screen.queryByText('Check if this copy is mine')).toBeNull();
  });

  it('is not offered for a copy of another owner', async () => {
    await downloadAs(mem, fakeIo('a', TRIP, { server: { apiBaseUrl: testBinding().api_base_url, ownerId: 'owner-b' } }), TRIP);
    serve({});
    renderList();
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(screen.queryByText('Check if this copy is mine')).toBeNull();
  });

  it('a match makes the copy readable on the list', async () => {
    const manifest = await seedLegacy();
    serve(manifest);
    renderList();
    const button = await screen.findByRole('button', { name: 'Check if locked offline copy 1 is mine' });
    await act(async () => fireEvent.press(button));
    await waitFor(() => expect(screen.getByText(TITLE)).toBeTruthy());
    expect(screen.queryByText('Locked offline copy')).toBeNull();
  });

  it.each([
    ['a different package', () => parts('b', TRIP).manifest, 200],
    ['404', () => ({ detail: { code: 'TRIP_NOT_FOUND', message: 'x' } }), 404],
  ] as const)('%s shows the generic message and keeps the copy locked', async (_n, body, status) => {
    await seedLegacy();
    const before = rowsJson();
    serve(body(), status);
    renderList();
    const button = await screen.findByRole('button', { name: 'Check if locked offline copy 1 is mine' });
    await act(async () => fireEvent.press(button));
    await waitFor(() => expect(screen.getByText(RECOVERY_FAILED_TEXT)).toBeTruthy());
    expect(screen.getByText('Locked offline copy')).toBeTruthy();
    expect(screen.queryByText(TITLE)).toBeNull();
    expect(rowsJson()).toBe(before);
  });
});
