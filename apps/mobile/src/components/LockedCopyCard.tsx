import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Alert, View } from 'react-native';

import { lockedCopyMessage, useAccessContext } from '../auth/useAccess';
import { describeError } from '../hooks/useLoad';
import { removeTripOffline } from '../offline';
import { Body, Button, Card, ErrorText, Heading } from './ui';

/** Approximate stored size; the only fact shown about a locked copy. */
export const sizeText = (bytes: number | null) => (bytes === null ? 'Size unknown' : `About ${Math.max(1, Math.ceil(bytes / 1024))} KB on this device`);

/**
 * An offline copy the current identity may not read. Shows nothing about it except its size: no title, dates, trip id,
 * owner or server, neither on screen nor in accessibility labels, and no live-region announcement. Offers sign-in
 * and a confirmed removal (which also destroys the copy's key).
 */
export function LockedCopyCard({
  tripId,
  sizeBytes,
  ordinal,
  onRemoved,
}: {
  tripId: string;
  sizeBytes: number | null;
  /** 1-based position among locked copies on the screen, so repeated buttons have distinct labels. */
  ordinal?: number;
  onRemoved?: () => void;
}) {
  const router = useRouter();
  const { state } = useAccessContext();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const which = ordinal ? ` ${ordinal}` : '';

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
      {!!error && <ErrorText>{error}</ErrorText>}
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
