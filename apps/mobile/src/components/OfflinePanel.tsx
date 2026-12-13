import { useCallback, useEffect, useState } from 'react';
import { Alert } from 'react-native';

import { OfflineError } from '../api/client';
import { describeError } from '../hooks/useLoad';
import { usePushOnce } from '../hooks/usePushOnce';
import { localTime } from '../lib/format';
import { downloadTrip, offlineStore, removeTripOffline } from '../offline';
import { OfflinePackageError, copyAge, copyFor, type CopySummary } from '../offline/package';
import { OfflineCopyPrompts } from './OfflineCopyPrompts';
import { Body, Button, Card, ErrorText, Heading } from './ui';

/** User-controlled offline copy of one trip: download, refresh, open and remove. Nothing downloads on its own. */
export function OfflinePanel({ tripId, online, currentVersionId }: { tripId: string; online: boolean; currentVersionId?: string }) {
  const pushOnce = usePushOnce();
  const [copy, setCopy] = useState<CopySummary | null | undefined>(undefined);
  const [unreadable, setUnreadable] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      setCopy(await copyFor(offlineStore, tripId));
      setUnreadable(false);
    } catch (e) {
      setCopy(null);
      setUnreadable(true); // there may be a copy we cannot read: keep "Remove" available
      setError(`This device's offline copies could not be read: ${describeError(e)}`);
    }
  }, [tripId]);
  useEffect(() => {
    refresh();
  }, [refresh]);

  const download = async () => {
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const res = await downloadTrip(tripId, (p) => setProgress(`Downloading part ${p.done} of ${p.total}…`));
      setMessage(
        res.status === 'up_to_date'
          ? 'Your offline copy is already up to date.'
          : `Offline copy saved and integrity-checked${res.resumed ? ` (resumed ${res.resumed} part(s) from an interrupted download)` : ''}` +
              `${res.repaired ? '; the previous copy could not be read on this device and was replaced' : ''}.`,
      );
    } catch (e) {
      if (e instanceof OfflineError) setError('No connection. Any parts already checked were kept; try again when online.');
      else if (e instanceof OfflinePackageError) setError(e.message);
      else setError(describeError(e));
    } finally {
      setProgress(null);
      setBusy(false);
      await refresh();
    }
  };

  const remove = () =>
    Alert.alert('Remove offline copy?', 'Deletes this trip’s itinerary, places and private bookings from this device.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Remove',
        style: 'destructive',
        onPress: async () => {
          setError(null);
          try {
            await removeTripOffline(tripId);
            setMessage('Offline copy removed from this device.');
          } catch (e) {
            setError(e instanceof OfflinePackageError ? e.message : describeError(e));
          } finally {
            await refresh();
          }
        },
      },
    ]);

  const ok = copy?.state === 'ok';
  const age = ok ? copyAge({ activatedAt: copy.activatedAt!, lastCheckedAt: copy.lastCheckedAt }, new Date()) : null;
  const newer = ok && online && !!currentVersionId && copy.versionId !== currentVersionId;
  return (
    <Card>
      <Heading>Offline copy</Heading>
      <OfflineCopyPrompts tripId={tripId} onRemoved={() => void refresh()} />
      {copy === undefined ? (
        <Body muted>Checking this device…</Body>
      ) : unreadable ? (
        <Body muted>Whether this trip is saved on this device is unknown right now (see the error below).</Body>
      ) : ok ? (
        <Body muted>
          {`Saved on this device (version ${copy.versionNumber}, ${Math.ceil((copy.totalBytes ?? 0) / 1024)} KB). ` +
            `Last confirmed with the server ${localTime(age!.since)}.` +
            (age!.stale ? ' May be out of date.' : '')}
        </Body>
      ) : copy?.state === 'damaged' ? (
        <ErrorText>The offline copy on this device cannot be read (for example after restoring the phone). Download it again or remove it.</ErrorText>
      ) : (
        <Body muted>Not saved on this device. Download it to read the itinerary, saved places and your bookings without a connection.</Body>
      )}
      {newer && <ErrorText>A newer version of this plan exists. Refresh your offline copy before you travel.</ErrorText>}
      {copy?.state === 'interrupted' && !busy && <Body muted>An earlier download was interrupted; downloading again resumes it.</Body>}
      {!!progress && <Body>{progress}</Body>}
      {!!message && <Body>{message}</Body>}
      {!!error && <ErrorText>{error}</ErrorText>}
      <Button
        label={copy ? 'Refresh offline copy' : 'Download trip for offline use'}
        hint="Downloads itinerary, saved places and your bookings; the current copy is kept until the new one is checked"
        onPress={download}
        disabled={busy || !online}
      />
      {ok && <Button label="Open offline copy" tone="secondary" onPress={() => pushOnce(`/trip/${tripId}/offline`)} />}
      {(copy || unreadable) && <Button label="Remove offline copy" tone="danger" onPress={remove} disabled={busy} />}
    </Card>
  );
}
