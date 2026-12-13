import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Alert, View } from 'react-native';

import { lockedCopyMessage, useAccessContext } from '../auth/useAccess';
import { describeError } from '../hooks/useLoad';
import { recoverLegacyCopy, removeTripOffline } from '../offline';
import { Body, Button, Card, ErrorText, Heading } from './ui';

/** Approximate stored size; the only fact shown about a locked copy. */
export const sizeText = (bytes: number | null) => (bytes === null ? 'Size unknown' : `About ${Math.max(1, Math.ceil(bytes / 1024))} KB on this device`);

/** Shown for every failed legacy recovery, whatever the reason (it never says which owner or server it belongs to). */
export const RECOVERY_FAILED_TEXT = 'We couldn’t confirm this copy belongs to you. You can keep it or remove it from this device.';

/**
 * An offline copy the current identity may not read. Shows nothing about it except its size: no title, dates, trip id,
 * owner or server, neither on screen nor in accessibility labels, and no live-region announcement. Offers sign-in
 * and a confirmed removal (which also destroys the copy's key). For a legacy copy of unknown origin, while the
 * session is verified, it also offers "Check if this copy is mine" (policy I; explicit action only).
 */
export function LockedCopyCard({
  tripId,
  sizeBytes,
  ordinal,
  unknownOrigin = false,
  onRemoved,
  onRecovered,
}: {
  tripId: string;
  sizeBytes: number | null;
  /** 1-based position among locked copies on the screen, so repeated buttons have distinct labels. */
  ordinal?: number;
  /** Locked only because it is a legacy copy with an unknown identity (LockedCopy.unknownOrigin). */
  unknownOrigin?: boolean;
  onRemoved?: () => void;
  /** The copy was confirmed as the current owner's and is readable now. */
  onRecovered?: () => void;
}) {
  const router = useRouter();
  const { state } = useAccessContext();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const which = ordinal ? ` ${ordinal}` : '';

  const check = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await recoverLegacyCopy(tripId);
      if (res.status === 'recovered') onRecovered?.();
      else setNotice(RECOVERY_FAILED_TEXT);
    } catch {
      setNotice(RECOVERY_FAILED_TEXT);
    } finally {
      setBusy(false);
    }
  };

  const remove = () =>
    Alert.alert(
      'Remove locked offline copy?',
      'Deletes this offline copy, including any bookings saved with it, from this device. It cannot be opened or recovered afterwards. Nothing on the server changes.',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Remove',
          style: 'destructive',
          onPress: async () => {
            setBusy(true);
            setError(null);
            try {
              await removeTripOffline(tripId);
              onRemoved?.();
            } catch (e) {
              setError(describeError(e));
            } finally {
              setBusy(false);
            }
          },
        },
      ],
    );

  return (
    <Card>
      <View style={{ gap: 6 }}>
        <Heading>Locked offline copy</Heading>
        <Body muted>{sizeText(sizeBytes)}</Body>
        <Body muted>{lockedCopyMessage(state)}</Body>
      </View>
      {!!notice && <Body>{notice}</Body>}
      {!!error && <ErrorText>{error}</ErrorText>}
      {state === 'verified' && unknownOrigin && (
        <Button
          label="Check if this copy is mine"
          a11yLabel={`Check if locked offline copy${which} is mine`}
          hint="Asks the server whether this copy matches your trip. Nothing on this device is opened or changed unless it matches."
          tone="secondary"
          onPress={check}
          disabled={busy}
        />
      )}
      <Button label="Sign in" a11yLabel={`Sign in to open locked offline copy${which}`} tone="secondary" onPress={() => router.push('/account')} />
      <Button
        label="Remove from this device"
        a11yLabel={`Remove locked offline copy${which} from this device`}
        tone="danger"
        onPress={remove}
        disabled={busy}
      />
    </Card>
  );
}
