import { useState } from 'react';
import { TextInput } from 'react-native';

import { APP_VARIANT, getAuthClient } from '../api/client';
import { AuthError, isDevAuthClient } from '../auth';
import { session, type VerifyResult } from '../auth/session';
import { useAccessContext } from '../auth/useAccess';
import { describeError } from '../hooks/useLoad';
import { Body, Button, Card, ErrorText, Heading, s } from './ui';

const VERIFY_TEXT: Partial<Record<VerifyResult, string>> = {
  unreachable: 'Could not reach the server to check your sign-in. Try again when online.',
  error: 'The server’s answer could not be used. Try again later.',
  rejected: 'The server did not accept this sign-in.',
};

/**
 * Account state and sign-in/sign-out. Shows only the owner id the SERVER verified (never a locally chosen value).
 * In the development variant only, also: choose the development user, and test controls to expire or reject the
 * session. Those controls are not rendered at all in any other variant.
 */
export function AccountPanel({ variant = APP_VARIANT }: { variant?: string }) {
  const { state, binding } = useAccessContext();
  const client = getAuthClient();
  const dev = variant === 'development' && isDevAuthClient(client) ? client : null;
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [devUser, setDevUser] = useState('');
  const [rejecting, setRejecting] = useState(false);

  const status =
    state === 'verified' && binding
      ? `Signed in as ${binding.owner_id}.`
      : state === 'offline_trusted' && binding
        ? `Using your saved sign-in (${binding.owner_id}); not confirmed with the server yet.`
        : state === 'rejected'
          ? 'Session ended. Sign in again to open your offline copies.'
          : 'Signed out. Offline copies saved on this device are locked.';

  const act = async (op: () => Promise<VerifyResult | void>) => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const r = await op();
      if (r && VERIFY_TEXT[r]) setMessage(VERIFY_TEXT[r]!);
    } catch (e) {
      setError(e instanceof AuthError ? e.message : describeError(e));
    } finally {
      setBusy(false);
    }
  };

  const signedIn = state === 'verified' || state === 'offline_trusted';
  return (
    <Card>
      <Heading>Account</Heading>
      <Body muted>{status}</Body>
      {!!message && <Body>{message}</Body>}
      {!!error && <ErrorText>{error}</ErrorText>}
      {(signedIn || state === 'rejected') && (
        <Button
          label="Sign out"
          hint="Locks offline copies on this device until you sign in again. Nothing is deleted."
          tone="secondary"
          onPress={() => void act(() => session.signOut())}
          disabled={busy}
        />
      )}
      {state !== 'verified' && <Button label="Sign in" onPress={() => void act(() => session.signIn())} disabled={busy} />}
      {dev && (
        <>
          <Body muted>Development sign-in (development builds only)</Body>
          <TextInput
            style={s.input}
            value={devUser}
            onChangeText={setDevUser}
            autoCapitalize="none"
            autoCorrect={false}
            placeholder="Development user id"
            placeholderTextColor="#7d8b97"
            accessibilityLabel="Development user id"
          />
          <Button
            label="Sign in as this development user"
            tone="secondary"
            disabled={busy || devUser.trim() === ''}
            onPress={() =>
              void act(async () => {
                dev.selectUser(devUser.trim());
                return session.signIn();
              })
            }
          />
          <Button
            label="Expire session (test)"
            hint="Treats the live sign-in as expired; offline copies stay readable through the saved sign-in"
            tone="secondary"
            disabled={busy || !signedIn}
            onPress={() => session.markExpired()}
          />
          <Button
            label={rejecting ? 'Stop simulating rejection (test)' : 'Simulate rejection (test)'}
            hint="Sends no identity, so the server answers a real 401"
            tone="secondary"
            disabled={busy}
            onPress={() =>
              void act(async () => {
                const next = !rejecting;
                dev.simulateRejection(next);
                setRejecting(next);
                if (next) return session.verify();
              })
            }
          />
        </>
      )}
    </Card>
  );
}
