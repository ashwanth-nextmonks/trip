import { render, screen, waitFor } from '@testing-library/react-native';
import Storage from 'expo-sqlite/kv-store';

import { loadTripView, TripOverviewScreen } from '../screens/TripOverviewScreen';
import { loadSnapshot, saveSnapshot } from '../storage/cache';
import * as offline from '../offline';
import { startupHousekeeping } from '../offline';
import { destroyKey } from '../offline/crypto';
import { downloadPackage, listCopies } from '../offline/package';
import { getPrompts, resetPrompts } from '../offline/prompts';
import { trip, version } from '../test-utils/fixtures';
import { INSTANCE, NOW, TRIP, fakeIo } from '../test-utils/offline';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body });

beforeEach(() => {
  mockFetch.mockReset();
  resetPrompts();
});
afterEach(async () => {
  await offline.removeAllOfflineData();
  await destroyKey(TRIP);
});

const tripNotFound = { ok: false, status: 404, json: async () => ({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }) };
const statusCalls = () => mockFetch.mock.calls.filter(([u]) => new URL(String(u)).pathname === `/v1/trips/${TRIP}/status`).length;

describe('offline behaviour of the live trip screen', () => {
  it('writes no automatic copy to the device when online', async () => {
    mockFetch.mockResolvedValueOnce(reply(trip)).mockResolvedValueOnce(reply(version));
    const online = await loadTripView('t1');
    expect(online.version.id).toBe('v1');
    expect(await Storage.getItem('trip-snapshot:t1')).toBeNull();
  });

  it('offline, reports the failure and points to the user-controlled offline copy', async () => {
    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    render(<TripOverviewScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(/Cannot reach the trip server/)).toBeTruthy());
    expect(screen.getByRole('button', { name: 'Open offline copy' })).toBeTruthy();
    expect(screen.queryByText('Day 1')).toBeNull(); // nothing invented or shown from an automatic cache
  });

  it.each([
    ['a non-API 404 (captive portal, proxy, wrong address)', { detail: 'Not Found' }],
    ['a different API 404', { detail: { code: 'VERSION_NOT_FOUND', message: 'Version not found' } }],
  ])('%s never removes the saved offline copy', async (_name, body) => {
    const spy = jest.spyOn(offline, 'removeTripOffline');
    mockFetch.mockResolvedValue({ ok: false, status: 404, json: async () => body });
    await expect(loadTripView('t1')).rejects.toBeTruthy();
    expect(spy).not.toHaveBeenCalled();
    spy.mockRestore();
  });

  it("the API's TRIP_NOT_FOUND alone deletes nothing: the copy and legacy snapshot stay, the status is checked, the user is asked", async () => {
    // Old rule: this 404 removed the offline copy and the snapshot. A 404 is not proof of deletion (ADR 0003).
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await saveSnapshot({ trip: { ...trip, id: TRIP }, version, bookings: trip.bookings, savedAt: NOW.toISOString() }, NOW);
    const remove = jest.spyOn(offline, 'removeTripOffline');
    mockFetch.mockResolvedValue(tripNotFound); // the trip and its status: 404 everywhere, no tombstone
    await expect(loadTripView(TRIP)).rejects.toMatchObject({ code: 'TRIP_NOT_FOUND' });
    await waitFor(() => expect(getPrompts().asks.map((a) => [a.tripId, a.reason])).toEqual([[TRIP, 'not_found']]));
    expect(statusCalls()).toBe(1);
    expect(remove).not.toHaveBeenCalled();
    expect((await listCopies(offline.offlineStore)).map((c) => c.tripId)).toEqual([TRIP]);
    expect(await loadSnapshot(TRIP, NOW)).not.toBeNull();
    remove.mockRestore();
  });

  it('after a 404, only a confirmed deletion from the copy’s own server removes the copy and the snapshot', async () => {
    await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
    await saveSnapshot({ trip: { ...trip, id: TRIP }, version, bookings: trip.bookings, savedAt: NOW.toISOString() }, NOW);
    mockFetch.mockImplementation(async (url: string) =>
      new URL(String(url)).pathname.endsWith('/status')
        ? { ok: true, status: 200, json: async () => ({ trip_id: TRIP, state: 'deleted', deleted_at: '2026-10-20T00:00:00+00:00', server_instance_id: INSTANCE }) }
        : tripNotFound,
    );
    await expect(loadTripView(TRIP)).rejects.toMatchObject({ code: 'TRIP_NOT_FOUND' });
    await waitFor(() => expect(getPrompts().notices.map((n) => n.tripId)).toEqual([TRIP]));
    expect(await listCopies(offline.offlineStore)).toEqual([]);
    expect(await loadSnapshot(TRIP, NOW)).toBeNull();
    expect(getPrompts().asks).toEqual([]);
  });

  it('startup removes legacy unencrypted snapshots written by earlier builds', async () => {
    await saveSnapshot({ trip, version, bookings: trip.bookings, savedAt: '2026-10-12T10:00:00Z' }, new Date('2026-10-12T10:00:00Z'));
    expect(await loadSnapshot('t1', new Date('2026-10-12T10:00:00Z'))).not.toBeNull();
    await startupHousekeeping(new Date('2026-10-12T10:00:00Z'));
    expect(await loadSnapshot('t1', new Date('2026-10-12T10:00:00Z'))).toBeNull();
  });
});
