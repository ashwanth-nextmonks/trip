import { render, screen, waitFor } from '@testing-library/react-native';

import { loadTripView, TripOverviewScreen } from '../screens/TripOverviewScreen';
import { saveSnapshot } from '../storage/cache';
import { trip, version } from '../test-utils/fixtures';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown) => ({ ok: true, status: 200, json: async () => body });

beforeEach(() => mockFetch.mockReset());

describe('offline behaviour', () => {
  it('saves a snapshot online and serves it when the server is unreachable', async () => {
    mockFetch.mockResolvedValueOnce(reply(trip)).mockResolvedValueOnce(reply(version));
    const online = await loadTripView('t1');
    expect(online.fromCache).toBe(false);

    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    const offline = await loadTripView('t1');
    expect(offline.fromCache).toBe(true);
    expect(offline.version.id).toBe('v1');
  });

  it('shows an offline banner and disables every write action', async () => {
    await saveSnapshot({ trip, version, bookings: trip.bookings, savedAt: '2026-10-12T10:00:00Z' });
    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    render(<TripOverviewScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(/Offline – showing the copy saved/)).toBeTruthy());
    for (const name of ['Edit itinerary (new draft)', 'Travelers', 'AI permissions']) {
      expect(screen.getByRole('button', { name }).props.accessibilityState.disabled).toBe(true);
    }
  });

  it('without a cached copy, reports the failure instead of showing invented data', async () => {
    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    render(<TripOverviewScreen tripId="never-cached" />);
    await waitFor(() => expect(screen.getByText(/Cannot reach the trip server/)).toBeTruthy());
  });
});
