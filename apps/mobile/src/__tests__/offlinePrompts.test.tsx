// WP-OFFLINE: the same inline question appears wherever a copy is opened or managed (offline copy screen, offline
// panel, live trip screen after a 404), and the live trip screen loading a trip clears an old "keep" decision.
// Synthetic data only.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react-native';
import { Alert } from 'react-native';

import { OfflinePanel } from '../components/OfflinePanel';
import * as offline from '../offline';
import { destroyKey } from '../offline/crypto';
import type { memoryStore } from '../offline/memoryStore';
import { currentServer, downloadPackage, listCopies } from '../offline/package';
import { getPrompts, resetPrompts } from '../offline/prompts';
import { serverKeyOf } from '../offline/reconcile';
import { OfflineTripScreen } from '../screens/OfflineTripScreen';
import { TripOverviewScreen } from '../screens/TripOverviewScreen';
import { trip, version } from '../test-utils/fixtures';
import { INSTANCE, TRIP, fakeIo } from '../test-utils/offline';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const TITLE = 'vegas-pilot-2026'; // the synthetic package's title
const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status < 400, status, json: async () => body });

const replace = jest.fn();
beforeEach(async () => {
  mockFetch.mockReset();
  replace.mockReset();
  resetPrompts();
  const routerModule = jest.requireMock<{ useRouter: () => unknown }>('expo-router');
  jest.spyOn(routerModule, 'useRouter').mockReturnValue({ push: jest.fn(), replace, back: jest.fn() });
  await downloadPackage(offline.offlineStore, fakeIo('a', TRIP), TRIP);
});
afterEach(async () => {
  await act(async () => offline.removeAllOfflineData());
  await destroyKey(TRIP);
  jest.restoreAllMocks();
});

const askAbout = () => offline.reconcileOfflineCopies([], async () => ({ kind: 'not_found' }));
const keepButton = () => screen.queryByRole('button', { name: `Keep ${TITLE} on this device` });
const copyIds = async () => (await listCopies(offline.offlineStore)).map((c) => c.tripId);
const settle = async () => {
  for (let i = 0; i < 6; i++) await act(async () => {});
};

describe('the question on other screens', () => {
  it('OfflineTripScreen shows it; Remove (confirmed) removes the copy and leaves the screen', async () => {
    await askAbout();
    render(<OfflineTripScreen tripId={TRIP} />);
    await waitFor(() => expect(keepButton()).toBeTruthy());
    expect(screen.getByText(`Keep ${TITLE} on this device?`)).toBeTruthy();
    expect(screen.getAllByText('2026-10-21 → 2026-10-27')).toHaveLength(2); // the question and the copy itself
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    fireEvent.press(screen.getByRole('button', { name: `Remove ${TITLE} from this device` }));
    expect(await copyIds()).toEqual([TRIP]);
    await act(async () => alert.mock.calls[0][2]!.find((b) => b.style === 'destructive')!.onPress!());
    expect(await copyIds()).toEqual([]);
    expect(replace).toHaveBeenCalledWith('/');
  });

  it('OfflinePanel shows it; Keep stores the decision for this server and hides it', async () => {
    await askAbout();
    render(<OfflinePanel tripId={TRIP} online />);
    await waitFor(() => expect(keepButton()).toBeTruthy());
    fireEvent.press(keepButton()!);
    await settle(); // keepCopy is asynchronous
    expect(keepButton()).toBeNull();
    expect([...mem.decisions.values()]).toEqual([
      expect.objectContaining({ trip_id: TRIP, server_key: serverKeyOf(currentServer()), server_instance_id: null }),
    ]);
    expect(await copyIds()).toEqual([TRIP]);
  });

  it('only the screen’s own trip is shown', async () => {
    await askAbout();
    render(<OfflinePanel tripId="another-trip" online />);
    await waitFor(() => expect(screen.getByText(/Not saved on this device/)).toBeTruthy());
    expect(keepButton()).toBeNull();
  });
});

describe('TripOverviewScreen', () => {
  it('(i) a 404 deletes nothing; the question appears on the screen', async () => {
    mockFetch.mockResolvedValue(reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404));
    render(<TripOverviewScreen tripId={TRIP} />);
    await waitFor(() => expect(keepButton()).toBeTruthy());
    expect(screen.getByText('Trip not found')).toBeTruthy();
    expect(await copyIds()).toEqual([TRIP]);
    expect(mem.parts.size).toBe(3);
  });

  it('(i) a 404 followed by a confirmed deletion shows the removal notice', async () => {
    mockFetch.mockImplementation(async (url: string) =>
      new URL(String(url)).pathname.endsWith('/status')
        ? reply({ trip_id: TRIP, state: 'deleted', deleted_at: '2026-10-20T00:00:00+00:00', server_instance_id: INSTANCE })
        : reply({ detail: { code: 'TRIP_NOT_FOUND', message: 'Trip not found' } }, 404),
    );
    render(<TripOverviewScreen tripId={TRIP} />);
    await waitFor(() => expect(screen.getByText(`Trip ${TITLE} was deleted on the server; removed from this device.`)).toBeTruthy());
    expect(await copyIds()).toEqual([]);
  });

  it('loading the trip from this server clears an earlier keep decision and its question', async () => {
    await askAbout();
    await offline.keepCopy(getPrompts().asks[0]);
    expect(mem.decisions.size).toBe(1);
    mockFetch.mockImplementation(async (url: string) =>
      new URL(String(url)).pathname.includes('/versions/') ? reply(version) : reply({ ...trip, id: TRIP }),
    );
    render(<TripOverviewScreen tripId={TRIP} />);
    await waitFor(() => expect(mem.decisions.size).toBe(0));
    expect(await copyIds()).toEqual([TRIP]);
    expect(getPrompts().asks).toEqual([]);
  });
});
