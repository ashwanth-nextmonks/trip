/**
 * WP-OFFLINE-GAPS-FINAL D2: the account status must say what the session actually knows. `offline_trusted` means
 * "the saved sign-in is in use and the server has not confirmed it (yet)" — the device may be offline, the server may
 * be down, or its answer may have been too slow (VERIFY_TIMEOUT_MS). Native run: a 5 s answer under emulator load
 * timed out and the panel claimed "Offline" while the network was up.
 */
import { render, screen } from '@testing-library/react-native';

import { AccountPanel } from '../components/AccountPanel';
import { setTestAccess, testBinding } from '../test-utils/session';

const OWNER = testBinding().owner_id;

describe('account status label', () => {
  it('offline_trusted does not claim to be offline; it says the saved sign-in is not confirmed yet', () => {
    setTestAccess('offline_trusted');
    render(<AccountPanel variant="production" />);
    expect(screen.getByText(`Using your saved sign-in (${OWNER}); not confirmed with the server yet.`)).toBeTruthy();
    expect(screen.queryByText(/^Offline:/)).toBeNull();
  });

  it.each([
    ['verified', `Signed in as ${OWNER}.`],
    ['rejected', 'Session ended. Sign in again to open your offline copies.'],
    ['signed_out', 'Signed out. Offline copies saved on this device are locked.'],
  ] as const)('%s keeps its label', (state, label) => {
    setTestAccess(state);
    render(<AccountPanel variant="production" />);
    expect(screen.getByText(label)).toBeTruthy();
  });
});
