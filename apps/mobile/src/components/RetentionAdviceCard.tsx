import { useFocusEffect } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { AccessibilityInfo, Alert, View } from 'react-native';

import { describeError } from '../hooks/useLoad';
import { chooseRetention, offlineStore, removeTripOffline } from '../offline';
import type { CopyView } from '../offline/package';
import { retentionAdvice, type RetentionAdvice } from '../offline/retention';
import { Body, Button, Card, ErrorText, Heading } from './ui';

/** `${tripId}|${packageId}` already announced this session: a suggestion is spoken at most once. */
const announced = new Set<string>();
const adviceKey = (a: Pick<RetentionAdvice, 'tripId' | 'packageId'>) => `${a.tripId}|${a.packageId}`;

/** Test helper. */
export function resetRetentionAnnouncements() {
  announced.clear();
}

const nameOf = (a: RetentionAdvice) => a.title ?? 'Offline copy';

/**
 * One inline card in "Saved on this device" suggesting what to do with offline copies of trips that ended more than
 * 30 days ago (offline/retention.ts). Nothing is ever removed without the user: no notification, no modal, no timer.
 * Keep hides the suggestion for 180 days, Decide later for 30 days; Remove asks first and removes only this device's
 * copy and key, never the trip on the server. A new suggestion is announced once, and only while this screen is
 * focused (screens stay mounted under the stack; nothing is spoken over another screen).
 */
export function RetentionAdviceCard({ copies, onChanged }: { copies: readonly CopyView[]; onChanged?: () => void }) {
  const [advice, setAdvice] = useState<RetentionAdvice[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const focused = useRef(false);
  useFocusEffect(
    useCallback(() => {
      focused.current = true;
      return () => {
        focused.current = false;
      };
    }, []),
  );

  const refresh = useCallback(async () => {
    try {
      setAdvice(retentionAdvice(copies, await offlineStore.getRetentionChoices(), new Date()));
    } catch {
      setAdvice([]); // a suggestion is optional; never block the list on it
    }
  }, [copies]);
  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    const fresh = advice.filter((a) => !announced.has(adviceKey(a)));
    if (fresh.length === 0) return;
    for (const a of fresh) announced.add(adviceKey(a));
    if (!focused.current) return;
    try {
      AccessibilityInfo.announceForAccessibility(
        fresh.length === 1
          ? `Storage suggestion: the trip ${nameOf(fresh[0])} ended more than 30 days ago. Its offline copy has not been removed.`
          : `Storage suggestion: ${fresh.length} offline copies are of trips that ended more than 30 days ago. None has been removed.`,
      );
    } catch {
      // best effort; the card is on screen
    }
  }, [advice]);

  if (advice.length === 0) return null;

  const run = async (op: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await op();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
      await refresh();
      onChanged?.();
    }
  };

  const remove = (a: RetentionAdvice) =>
    Alert.alert(
      `Remove ${nameOf(a)} from this device?`,
      'Deletes this offline copy, including any bookings saved with it, and its encryption key from this device only. ' +
        'Your trip on the server is not deleted or changed, and you can download it again while online.',
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Remove from this device', style: 'destructive', onPress: () => void run(() => removeTripOffline(a.tripId)) },
      ],
    );

  return (
    <Card>
      <Heading>Storage suggestion</Heading>
      <Body muted>
        {advice.length === 1
          ? 'This trip ended more than 30 days ago. Its offline copy stays on this device until you remove it.'
          : 'These trips ended more than 30 days ago. Their offline copies stay on this device until you remove them.'}
      </Body>
      {!!error && <ErrorText>{error}</ErrorText>}
      {advice.map((a) => (
        <View key={adviceKey(a)} style={{ gap: 6 }}>
          <Body>{`${nameOf(a)} · ended ${a.endDate}`}</Body>
          <Button
            label="Keep"
            a11yLabel={`Keep the offline copy of ${nameOf(a)}`}
            hint="Keeps it and does not suggest this again for 180 days."
            tone="secondary"
            onPress={() => void run(() => chooseRetention(a, 'keep'))}
            disabled={busy}
          />
          <Button
            label="Remove"
            a11yLabel={`Remove the offline copy of ${nameOf(a)}`}
            hint="Asks first. Removes only this device’s copy; the trip on the server is not deleted."
            tone="danger"
            onPress={() => remove(a)}
            disabled={busy}
          />
          <Button
            label="Decide later"
            a11yLabel={`Decide later about the offline copy of ${nameOf(a)}`}
            hint="Nothing is removed. Suggested again in 30 days."
            tone="secondary"
            onPress={() => void run(() => chooseRetention(a, 'later'))}
            disabled={busy}
          />
        </View>
      ))}
    </Card>
  );
}
