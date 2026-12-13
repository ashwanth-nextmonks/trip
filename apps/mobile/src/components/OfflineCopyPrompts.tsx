import { useState, useSyncExternalStore } from 'react';
import { Alert, View } from 'react-native';

import { describeError } from '../hooks/useLoad';
import { keepCopy, removeCopyAfterAsk } from '../offline';
import { askTitle, decideLater, dismissNotice, getPrompts, subscribePrompts } from '../offline/prompts';
import type { Ask, AskReason } from '../offline/reconcile';
import { Body, Button, Card, ErrorText, Heading } from './ui';

export const usePrompts = () => useSyncExternalStore(subscribePrompts, getPrompts, getPrompts);

/** Why we are asking. Never claims the trip was deleted: only a confirmed deletion is removed automatically. */
export function askExplanation(a: Ask): string {
  const base = `This trip was not found on the server you are connected to (${a.host}).`;
  const why: Record<AskReason, string> = {
    not_found: 'It may have been deleted, or it may belong to another account or an earlier copy of the server’s data.',
    unreachable: 'The server could not be reached to check what happened to it.',
    unauthorized: 'The server did not allow this app to check what happened to it.',
    server_error: 'The server’s answer about it could not be used.',
    different_server: a.copyHost
      ? `This copy was saved from a different server or account (${a.copyHost}), so what happened to it cannot be confirmed here.`
      : 'This copy was saved from a different server or account, so what happened to it cannot be confirmed here.',
    unknown_server: 'This copy does not record which server it was saved from, so what happened to it cannot be confirmed.',
  };
  return `${base} ${why[a.reason]} Your offline copy and saved bookings are still on this device.`;
}

const datesText = (a: Ask) => (a.startDate && a.endDate ? `${a.startDate} → ${a.endDate}` : 'Dates unknown (copy unreadable)');

function AskCard({ ask, onRemoved }: { ask: Ask; onRemoved?: (tripId: string) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const title = askTitle(ask);

  const keep = async () => {
    setBusy(true);
    setError(null);
    try {
      await keepCopy(ask);
    } catch (e) {
      setError(`Could not save your choice: ${describeError(e)}`);
    } finally {
      setBusy(false);
    }
  };

  const remove = () =>
    Alert.alert(
      'Remove offline copy?',
      `Deletes ${title}’s itinerary, places and private bookings from this device. Nothing on the server changes.`,
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Remove',
          style: 'destructive',
          onPress: async () => {
            setBusy(true);
            setError(null);
            try {
              await removeCopyAfterAsk(ask.tripId);
              onRemoved?.(ask.tripId);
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
      <View accessibilityLiveRegion="polite" style={{ gap: 6 }}>
        <Heading>{`Keep ${title} on this device?`}</Heading>
        <Body>{title}</Body>
        <Body muted>{datesText(ask)}</Body>
        <Body muted>{askExplanation(ask)}</Body>
      </View>
      {!!error && <ErrorText>{error}</ErrorText>}
      <Button label="Keep on this device" a11yLabel={`Keep ${title} on this device`} onPress={keep} disabled={busy} />
      <Button
        label="Remove from this device"
        a11yLabel={`Remove ${title} from this device`}
        tone="danger"
        onPress={remove}
        disabled={busy}
      />
      <Button
        label="Decide later"
        a11yLabel={`Decide later about ${title}`}
        hint="Hides this question until the app restarts. Nothing is deleted."
        tone="secondary"
        onPress={() => decideLater(ask)}
        disabled={busy}
      />
    </Card>
  );
}

/**
 * Inline (non-modal) questions about offline copies the server could not confirm, and notices about copies removed
 * after a confirmed deletion. With `tripId`, only that trip's.
 */
export function OfflineCopyPrompts({ tripId, onRemoved }: { tripId?: string; onRemoved?: (tripId: string) => void }) {
  const { asks, notices } = usePrompts();
  const mine = <T extends { tripId: string }>(xs: T[]) => (tripId ? xs.filter((x) => x.tripId === tripId) : xs);
  return (
    <>
      {mine(notices).map((n) => (
        <View
          key={`notice-${n.tripId}`}
          accessibilityLiveRegion="polite"
          style={{ backgroundColor: '#17324a', padding: 14, borderRadius: 10, gap: 8 }}
        >
          <Body>{n.message}</Body>
          <Button
            label="Dismiss"
            a11yLabel={`Dismiss notice about ${n.title ?? 'removed offline copy'}`}
            tone="secondary"
            onPress={() => dismissNotice(n.tripId)}
          />
        </View>
      ))}
      {mine(asks).map((a) => (
        <AskCard key={`ask-${a.tripId}`} ask={a} onRemoved={onRemoved} />
      ))}
    </>
  );
}
