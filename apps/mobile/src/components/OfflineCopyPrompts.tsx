import { useFocusEffect } from 'expo-router';
import { useCallback, useState, useSyncExternalStore } from 'react';
import { Alert, View } from 'react-native';

import { accessAllowedState } from '../auth/session';
import { useAccessContext } from '../auth/useAccess';
import { describeError } from '../hooks/useLoad';
import { keepCopy, removeCopyAfterAsk } from '../offline';
import { askTitle, decideLater, dismissNotice, getPrompts, registerPromptViewer, subscribePrompts } from '../offline/prompts';
import type { Ask, AskReason } from '../offline/reconcile';
import { Body, Button, Card, ErrorText, Heading } from './ui';

export const usePrompts = () => useSyncExternalStore(subscribePrompts, getPrompts, getPrompts);

/** Background of the removal notice (the info banner colour). */
export const NOTICE_BG = '#17324a';

/**
 * Why we are asking. Never claims the trip was deleted: only a confirmed deletion is removed automatically. Only
 * when the server itself answered "deleted" (but the copy could not be matched to it) does the text say so, and
 * then it also says the copy was not removed.
 */
export function askExplanation(a: Ask): string {
  const base = a.reportedDeleted
    ? `The server you are connected to (${a.host}) reports this trip as deleted, but this offline copy cannot be matched to that server, so it was not removed.`
    : `This trip was not found on the server you are connected to (${a.host}).`;
  const why: Record<AskReason, string> = {
    not_found: 'It may have been removed from the server, or it may belong to another account or an earlier copy of the server’s data.',
    unreachable: 'The server could not be reached to check what happened to it.',
    unauthorized: 'The server did not allow this app to check what happened to it.',
    server_error: 'The server’s answer about it could not be used.',
    different_server: a.copyHost
      ? `This copy was saved from a different server or account (${a.copyHost}), so what happened to it cannot be confirmed here.`
      : 'This copy was saved from a different server or account, so what happened to it cannot be confirmed here.',
    server_replaced: `The server’s data appears to have been replaced since this copy was saved (${a.copyHost ?? a.host}).`,
    unknown_server: 'This copy does not record which server it was saved from, so what happened to it cannot be confirmed.',
    incomplete_copy: 'This copy was not fully saved (its download did not finish), so it cannot be matched to the server it came from.',
  };
  return `${base} ${why[a.reason]} Your offline copy and saved bookings are still on this device.`;
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

/**
 * A plain ISO local date ("2026-10-21") in words ("21 October 2026"), read straight from its digits: no Date
 * object, so no timezone conversion can shift the day. Anything else is returned unchanged.
 */
export function dateInWords(iso: string): string {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!m) return iso;
  const [year, month, day] = [Number(m[1]), Number(m[2]), Number(m[3])];
  const leap = (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
  const daysIn = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (month < 1 || month > 12 || day < 1 || day > daysIn[month - 1]) return iso;
  return `${day} ${MONTHS[month - 1]} ${m[1]}`;
}

const datesText = (a: Ask) => (a.startDate && a.endDate ? `${a.startDate} → ${a.endDate}` : 'Dates unknown (copy unreadable)');
const datesLabel = (a: Ask) =>
  a.startDate && a.endDate ? `${dateInWords(a.startDate)} to ${dateInWords(a.endDate)}` : 'Dates unknown (copy unreadable)';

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

  // No live region here: the new question is announced once by publishOutcome (AccessibilityInfo works on both
  // platforms; a live region is Android-only and would make TalkBack read it a second time).
  return (
    <Card>
      <View style={{ gap: 6 }}>
        <Heading>{`Keep ${title} on this device?`}</Heading>
        <Body muted a11yLabel={datesLabel(ask)}>
          {datesText(ask)}
        </Body>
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
 * after a confirmed deletion. With `tripId`, only that trip's. While its screen is FOCUSED, new results it shows are
 * announced to screen readers (once, by publishOutcome; no live regions). Screens stay mounted under the stack
 * (the trip list is its root), so mounting alone must not count: nothing is spoken over SOS or another trip.
 * Returning to the screen does not announce again; the result is simply on screen, in reading order.
 */
export function OfflineCopyPrompts({ tripId, onRemoved }: { tripId?: string; onRemoved?: (tripId: string) => void }) {
  const { asks, notices } = usePrompts();
  const { state } = useAccessContext();
  useFocusEffect(useCallback(() => registerPromptViewer(tripId ?? null), [tripId]));
  // Questions and notices name trips: nothing is shown while copies are locked. (They are also cleared whenever the
  // session generation changes, and runs for a previous identity publish nothing; this is a further safeguard.)
  if (!accessAllowedState(state)) return null;
  const mine = <T extends { tripId: string }>(xs: T[]) => (tripId ? xs.filter((x) => x.tripId === tripId) : xs);
  return (
    <>
      {mine(notices).map((n) => (
        <View key={`notice-${n.tripId}`} style={{ backgroundColor: NOTICE_BG, padding: 14, borderRadius: 10, gap: 8 }}>
          <Body>{n.message}</Body>
          <Button
            label="Dismiss"
            a11yLabel={`Dismiss notice about ${n.title ?? 'removed offline copy'}`}
            tone="light"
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
