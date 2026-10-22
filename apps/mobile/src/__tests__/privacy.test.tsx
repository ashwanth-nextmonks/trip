import { fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import { apiConfigError } from '../api/client';
import { IssueList } from '../components/IssueList';
import { TripOverviewScreen } from '../screens/TripOverviewScreen';
import { clearAllSnapshots, isExpired, loadSnapshot, saveSnapshot, sweepExpiredSnapshots } from '../storage/cache';
import { issue, trip, version } from '../test-utils/fixtures';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const snapshot = { trip, version, bookings: trip.bookings, savedAt: '2026-10-12T10:00:00Z' };

beforeEach(async () => {
  mockFetch.mockReset();
  await clearAllSnapshots();
});

describe('client configuration', () => {
  it('fails closed for non-development builds without https', () => {
    expect(apiConfigError('http://192.168.1.5:8000', 'preview')).toMatch(/https/);
    expect(apiConfigError('', 'production')).toMatch(/No server address/);
    expect(apiConfigError('https://api.example.invalid', 'production')).toBeNull();
    expect(apiConfigError('http://192.168.1.5:8000', 'development')).toBeNull();
  });
});

describe('device copy retention', () => {
  it('expires 30 days after the trip ends and is removed on read', async () => {
    await saveSnapshot(snapshot);
    expect(isExpired(snapshot, new Date('2026-11-20T00:00:00Z'))).toBe(false);
    expect(isExpired(snapshot, new Date('2026-11-28T00:00:00Z'))).toBe(true);
    expect(await loadSnapshot('t1', new Date('2026-12-01T00:00:00Z'))).toBeNull();
    expect(await loadSnapshot('t1', new Date('2026-11-01T00:00:00Z'))).toBeNull(); // already deleted
  });

  it('sweeps expired copies at startup even if never reopened, and never re-saves them', async () => {
    await saveSnapshot(snapshot, new Date('2026-10-12T00:00:00Z'));
    await sweepExpiredSnapshots(new Date('2026-12-15T00:00:00Z'));
    expect(await loadSnapshot('t1', new Date('2026-10-12T00:00:00Z'))).toBeNull();
    await saveSnapshot(snapshot, new Date('2026-12-15T00:00:00Z'));
    expect(await loadSnapshot('t1', new Date('2026-10-12T00:00:00Z'))).toBeNull();
  });

  it('clears every saved trip on account deletion', async () => {
    await saveSnapshot(snapshot);
    await saveSnapshot({ ...snapshot, trip: { ...trip, id: 't2' } });
    await clearAllSnapshots();
    expect(await loadSnapshot('t1', new Date('2026-10-12T00:00:00Z'))).toBeNull();
    expect(await loadSnapshot('t2', new Date('2026-10-12T00:00:00Z'))).toBeNull();
  });

  it('drops the device copy when the server says the trip no longer exists', async () => {
    await saveSnapshot(snapshot);
    mockFetch.mockResolvedValue({ ok: false, status: 404, json: async () => ({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }) });
    render(<TripOverviewScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText('Trip not found')).toBeTruthy());
    expect(await loadSnapshot('t1', new Date('2026-10-12T00:00:00Z'))).toBeNull();
  });
});

describe('trust is not carried by stale copies', () => {
  it('never shows a legacy automatic copy, even a Travel-Ready one (offline copies downgrade it; see offlinePackage)', async () => {
    await saveSnapshot({ ...snapshot, version: { ...version, status: 'travel_ready' } });
    mockFetch.mockRejectedValue(new TypeError('Network request failed'));
    render(<TripOverviewScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(/Cannot reach the trip server/)).toBeTruthy());
    expect(screen.queryByLabelText('Status: Travel-Ready')).toBeNull();
    expect(screen.queryByText(/Offline – showing the copy saved/)).toBeNull();
  });
});

describe('attestations', () => {
  it('requires one tap per AI-suggested place', () => {
    const onAck = jest.fn();
    render(
      <IssueList
        onAcknowledge={onAck}
        issues={[
          issue({ code: 'AI_ADDED_PLACE_UNCONFIRMED', severity: 'high', fingerprint: 'p1', message: 'Place one' }),
          issue({ code: 'AI_ADDED_PLACE_UNCONFIRMED', severity: 'high', fingerprint: 'p2', message: 'Place two' }),
        ]}
      />,
    );
    const buttons = screen.getAllByText('I confirm this is a real place I intend to visit.');
    expect(buttons).toHaveLength(2);
    fireEvent.press(buttons[0]);
    expect(onAck).toHaveBeenCalledWith('AI_ADDED_PLACE_UNCONFIRMED', ['p1']);
  });
});
