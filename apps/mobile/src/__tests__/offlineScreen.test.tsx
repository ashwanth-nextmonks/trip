import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react-native';

import { usePushOnce } from '../hooks/usePushOnce';
import { Alert } from 'react-native';

import * as offline from '../offline';
import * as pkg from '../offline/package';
import { OfflineTripScreen } from '../screens/OfflineTripScreen';

describe('OfflineTripScreen when a read fails', () => {
  it('offers "Try again", deletes nothing by itself, and recovers on retry', async () => {
    const spy = jest
      .spyOn(pkg, 'loadOfflineTrip')
      .mockResolvedValueOnce({ status: 'error', message: 'database is busy' })
      .mockResolvedValueOnce({ status: 'none' });
    render(<OfflineTripScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(/could not be opened: database is busy/)).toBeTruthy());
    expect(screen.getByRole('button', { name: 'Try again' })).toBeTruthy();
    fireEvent.press(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByText(/No offline copy of this trip is saved/)).toBeTruthy());
    expect(spy).toHaveBeenCalledTimes(2);
    spy.mockRestore();
  });

  it('keeps a user-confirmed "Remove" when the error persists, so private data stays deletable offline', async () => {
    const load = jest.spyOn(pkg, 'loadOfflineTrip').mockResolvedValue({ status: 'error', message: 'keystore unavailable' });
    const remove = jest.spyOn(offline, 'removeTripOffline').mockResolvedValue();
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    render(<OfflineTripScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(/could not be opened: keystore unavailable/)).toBeTruthy());
    fireEvent.press(screen.getByRole('button', { name: 'Remove offline copy' }));
    expect(remove).not.toHaveBeenCalled(); // only after the user confirms
    const buttons = alert.mock.calls[0][2]!;
    await act(async () => buttons.find((b) => b.text === 'Remove')!.onPress!());
    expect(remove).toHaveBeenCalledWith('t1');
    [load, remove, alert].forEach((m) => m.mockRestore());
  });

  it('shows no "Remove" when nothing is saved', async () => {
    const load = jest.spyOn(pkg, 'loadOfflineTrip').mockResolvedValue({ status: 'none' });
    render(<OfflineTripScreen tripId="t1" />);
    await waitFor(() => expect(screen.getByText(/No offline copy of this trip is saved/)).toBeTruthy());
    expect(screen.queryByRole('button', { name: 'Remove offline copy' })).toBeNull();
    load.mockRestore();
  });
});

describe('usePushOnce', () => {
  it('opens one screen for a double tap, and again after the window', () => {
    const push = jest.fn();
    const routerModule = jest.requireMock<{ useRouter: () => unknown }>('expo-router');
    const spyRouter = jest.spyOn(routerModule, 'useRouter').mockReturnValue({ push, replace: jest.fn(), back: jest.fn() });
    const now = jest.spyOn(Date, 'now');
    const { result } = renderHook(() => usePushOnce(1500));
    now.mockReturnValue(1000);
    act(() => {
      result.current('/trip/x/offline');
      result.current('/trip/x/offline');
      result.current('/trip/x/offline');
    });
    expect(push).toHaveBeenCalledTimes(1);
    now.mockReturnValue(3000);
    act(() => result.current('/trip/x/offline'));
    expect(push).toHaveBeenCalledTimes(2);
    now.mockRestore();
    spyRouter.mockRestore();
  });
});
