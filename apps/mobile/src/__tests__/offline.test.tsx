import { render, screen, waitFor } from '@testing-library/react-native';
import Storage from 'expo-sqlite/kv-store';

import { loadTripView, TripOverviewScreen } from '../screens/TripOverviewScreen';
import { loadSnapshot, saveSnapshot } from '../storage/cache';
import * as offline from '../offline';
import { startupHousekeeping } from '../offline';
import { trip, version } from '../test-utils/fixtures';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body });

beforeEach(() => mockFetch.mockReset());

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

  it("the API's TRIP_NOT_FOUND removes the offline copy of a trip deleted elsewhere", async () => {
    const spy = jest.spyOn(offline, 'removeTripOffline').mockResolvedValue(undefined);
    mockFetch.mockResolvedValue({ ok: false, status: 404, json: async () => ({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }) });
    await expect(loadTripView('t1')).rejects.toBeTruthy();
    expect(spy).toHaveBeenCalledWith('t1');
    spy.mockRestore();
  });

  it('startup removes legacy unencrypted snapshots written by earlier builds', async () => {
    await saveSnapshot({ trip, version, bookings: trip.bookings, savedAt: '2026-10-12T10:00:00Z' }, new Date('2026-10-12T10:00:00Z'));
    expect(await loadSnapshot('t1', new Date('2026-10-12T10:00:00Z'))).not.toBeNull();
    await startupHousekeeping(new Date('2026-10-12T10:00:00Z'));
    expect(await loadSnapshot('t1', new Date('2026-10-12T10:00:00Z'))).toBeNull();
  });
});
