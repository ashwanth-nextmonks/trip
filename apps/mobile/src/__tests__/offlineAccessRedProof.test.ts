/**
 * WP-OFFLINE-GAPS red proof (black box, existing surfaces only). An offline copy saved under another sign-in, another
 * server, or with no recorded identity must never be decrypted or shown to the current identity. Written before the
 * fix and run against the unmodified code (see docs/acceptance/offline-gaps/red-proof-access.txt). Synthetic data only.
 */
import * as crypto from '../offline/crypto';
import * as offline from '../offline';
import type { memoryStore } from '../offline/memoryStore';
import { currentServer, downloadPackage, listCopies, loadOfflineTrip } from '../offline/package';
import { getPrompts, resetPrompts } from '../offline/prompts';
import { OTHER, TRIP, fakeIo } from '../test-utils/offline';
import { downloadAs } from '../test-utils/session';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const TITLE = 'vegas-pilot-2026';

/** Saves a copy recorded as downloaded by `server` (a different sign-in or server than the app's own). */
async function seedFrom(server: { apiBaseUrl: string; ownerId: string }, tripId = TRIP) {
  await downloadAs(mem, fakeIo('a', tripId, { server }), tripId);
}

beforeEach(async () => {
  resetPrompts();
  await offline.removeAllOfflineData();
});
afterEach(async () => {
  jest.restoreAllMocks();
  await offline.removeAllOfflineData();
});

describe('red proof: copies of another identity are never readable', () => {
  it('a copy saved by another owner (owner-b) does not open for the current identity', async () => {
    await seedFrom({ apiBaseUrl: currentServer().apiBaseUrl, ownerId: 'owner-b' });
    expect((await loadOfflineTrip(mem, TRIP)).status).not.toBe('ok');
  });

  it('a copy saved from another API URL does not open', async () => {
    await seedFrom({ apiBaseUrl: 'https://other.synthetic.invalid', ownerId: currentServer().ownerId });
    expect((await loadOfflineTrip(mem, TRIP)).status).not.toBe('ok');
  });

  it('a legacy copy with no recorded identity does not open, even though the app user is the default one', async () => {
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP);
    for (const r of mem.rows.values()) Object.assign(r, { api_base_url: null, owner_id: null, server_instance_id: null });
    expect((await loadOfflineTrip(mem, TRIP)).status).not.toBe('ok');
  });

  it('listing copies exposes no title or dates of another owner’s copy', async () => {
    await seedFrom({ apiBaseUrl: currentServer().apiBaseUrl, ownerId: 'owner-b' });
    const listed = JSON.stringify(await listCopies(mem));
    expect(listed).not.toContain(TITLE);
    expect(listed).not.toContain('2026-10-21');
    expect(listed).not.toContain('owner-b');
  });

  it('nothing of another owner’s copy is decrypted when listing or opening it', async () => {
    await seedFrom({ apiBaseUrl: currentServer().apiBaseUrl, ownerId: 'owner-b' });
    const open = jest.spyOn(crypto, 'open');
    await listCopies(mem);
    await loadOfflineTrip(mem, TRIP);
    expect(open).not.toHaveBeenCalled();
  });

  it('reconciliation never puts another owner’s title into a question', async () => {
    await seedFrom({ apiBaseUrl: currentServer().apiBaseUrl, ownerId: 'owner-b' });
    await seedFrom({ apiBaseUrl: 'https://other.synthetic.invalid', ownerId: currentServer().ownerId }, OTHER);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
    expect(JSON.stringify(getPrompts())).not.toContain(TITLE);
  });

  it('downloading over another owner’s copy is refused and leaves that copy untouched', async () => {
    await seedFrom({ apiBaseUrl: currentServer().apiBaseUrl, ownerId: 'owner-b' });
    const before = JSON.stringify([...mem.rows.values()]);
    const open = jest.spyOn(crypto, 'open');
    await expect(downloadPackage(mem, fakeIo('b', TRIP), TRIP)).rejects.toMatchObject({ code: 'LOCKED' });
    expect(open).not.toHaveBeenCalled();
    expect(JSON.stringify([...mem.rows.values()])).toBe(before);
  });
});
