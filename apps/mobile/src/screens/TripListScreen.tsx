import { Link, useFocusEffect, useRouter } from 'expo-router';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Pressable, Text, View } from 'react-native';

import { api, getAuthClient } from '../api/client';
import type { Trip } from '../api/types';
import { getAccessContext, session } from '../auth/session';
import { useAccessContext } from '../auth/useAccess';
import { AccountPanel } from '../components/AccountPanel';
import { LockedCopyCard } from '../components/LockedCopyCard';
import { OfflineCopyPrompts } from '../components/OfflineCopyPrompts';
import { RetentionAdviceCard } from '../components/RetentionAdviceCard';
import { Banner, Body, Button, Card, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';
import { usePushOnce } from '../hooks/usePushOnce';
import { localTime } from '../lib/format';
import {
  accountSnapshotCurrent,
  offlineStore,
  offlineWorkRunning,
  reconcileOfflineCopies,
  removeAllOfflineData,
  removeErasedAccountData,
  snapshotAccountCopies,
} from '../offline';
import { listCopies, type CopyView } from '../offline/package';

export function TripListScreen() {
  const router = useRouter();
  const pushOnce = usePushOnce();
  const trips = useLoad(() => api.get<Trip[]>('/v1/trips'), []);
  const reloadTrips = trips.reload; // stable: the loader has no dependencies
  // The list stays mounted under the stack, so refetch whenever it regains focus. The first focus is the mount,
  // which useLoad already fetches for.
  const focusedBefore = useRef(false);
  useFocusEffect(
    useCallback(() => {
      if (!focusedBefore.current) {
        focusedBefore.current = true;
        return;
      }
      void reloadTrips();
    }, [reloadTrips]),
  );
  // The pull indicator follows the latest list request, not the pull's own request: a pull superseded by a newer
  // reload (focus, import, another pull) must not keep spinning until its stale request settles, and a stale request
  // settling late must not clear the indicator while a newer one is still running. useLoad sets loading=true
  // synchronously in reload(), in the same batch as setPulling(true), so no render sees pulling cleared mid-request.
  // `pulling` is a dependency too: a request that starts and settles within one batch commits loading false -> false,
  // and keying on loading alone would then leave the indicator on.
  const [pulling, setPulling] = useState(false);
  useEffect(() => {
    if (pulling && !trips.loading) setPulling(false);
  }, [pulling, trips.loading]);
  /**
   * With no identity established yet (the cold-start check could not reach the server) private requests are refused,
   * so a manual refresh asks the server again too; a verified answer remounts the screens, which then reload.
   */
  const recheckSession = () => {
    if (getAccessContext().state === 'none') void session.verify();
  };
  const pullToRefresh = useCallback(() => {
    setPulling(true);
    recheckSession();
    return reloadTrips();
  }, [reloadTrips]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const { generation } = useAccessContext();
  const [offlineCopies, setOfflineCopies] = useState<CopyView[]>([]);
  const [copiesError, setCopiesError] = useState<string | null>(null);
  const loadOfflineCopies = useCallback(async () => {
    try {
      setOfflineCopies(await listCopies(offlineStore));
      setCopiesError(null);
    } catch (e) {
      setCopiesError(`Offline copies on this device could not be read: ${describeError(e)}`);
    }
    // generation: a sign-out or account switch re-reads what this identity may see
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [generation]);
  useEffect(() => {
    (async () => {
      await loadOfflineCopies(); // shown at once; status checks below can take up to their timeout
      // Reconciliation runs only after a fresh, successful online list (not an old list kept after a failed reload).
      // Even then, absence from the list removes nothing: only a confirmed deletion from the copy's own server does,
      // and every other case keeps the copy and asks (offline/reconcile.ts).
      if (trips.data && !trips.error && !trips.loading) {
        await reconcileOfflineCopies(trips.data.map((t) => t.id));
        await loadOfflineCopies();
      }
    })();
  }, [loadOfflineCopies, trips.data, trips.error, trips.loading]);

  const removeLocalCopies = () =>
    Alert.alert(
      'Remove all offline copies?',
      'Deletes every offline copy and saved booking on this device, including locked copies saved by other sign-ins or '
        + 'earlier app versions. Nothing on the server changes.',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Remove all',
          style: 'destructive',
          onPress: async () => {
            try {
              await removeAllOfflineData();
            } catch (e) {
              setError(describeError(e));
            } finally {
              await loadOfflineCopies();
            }
          },
        },
      ],
    );

  const importPilot = async () => {
    setBusy(true);
    setError(null);
    try {
      const trip = await api.post<Trip>('/v1/trips/import-pilot-fixture');
      void trips.reload();
      router.push(`/trip/${trip.id}`);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  // A download that finishes after the erase would save a copy of the erased account again (review L-d).
  const DOWNLOAD_RUNNING = 'An offline download is still running. Wait for it to finish, then try again.';
  const deleteMyData = () => {
    if (offlineWorkRunning()) {
      setError(DOWNLOAD_RUNNING);
      return;
    }
    Alert.alert(
      'Delete all my data?',
      'Permanently deletes every trip, traveler profile, AI permission and history entry for this account from '
        + 'the server, and this account’s offline copies and saved bookings on this device. Offline copies saved by '
        + 'earlier app versions or other sign-ins stay locked on this device; remove them with “Remove all offline '
        + 'copies from this device”. This cannot be undone. AI usage counts (no '
        + 'content) are kept without any link to your account.',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Delete everything',
          style: 'destructive',
          onPress: async () => {
            if (offlineWorkRunning()) {
              setError(DOWNLOAD_RUNNING);
              return;
            }
            setBusy(true);
            setError(null);
            const tripIds = trips.data?.map((t) => t.id) ?? [];
            try {
              // Privacy review M3: which copies are this account's is decided BEFORE the request (by stored identity,
              // nothing decrypted), so a rejection, sign-out or account switch while the server deletes cannot leave
              // them behind. The request goes out in the same tick as the check that the sign-in is still that one.
              const snap = await snapshotAccountCopies();
              if (offlineWorkRunning()) {
                setError(DOWNLOAD_RUNNING); // started while the snapshot was taken
                return;
              }
              if (!accountSnapshotCurrent(snap)) {
                setError('Your sign-in changed before your data could be deleted. Nothing was deleted. Try again.');
                return;
              }
              await api.del('/v1/me');
              // Confirmed (2xx). A failure or unknown outcome threw above: nothing on the device was removed.
              const { kept } = await removeErasedAccountData(snap, tripIds);
              if (getAccessContext().generation !== snap.generation) {
                // The sign-in ended or changed while the server was deleting; the copies were removed by stored
                // identity (other sign-ins' copies untouched). Say so in an alert: the screens remount.
                Alert.alert(
                  'Data deleted from the server',
                  kept.length > 0
                    ? 'Your sign-in ended or changed while the server was deleting your data. Some offline copies of '
                      + 'this account could not be removed from this device and are still on it, locked. Remove them '
                      + 'with “Remove” under “Saved on this device” or with “Remove all offline copies from this device”.'
                    : 'Your sign-in ended or changed while the server was deleting your data. The offline copies this '
                      + 'account could open, with their saved bookings and keys, were removed from this device. Offline '
                      + 'copies of other sign-ins were not touched.',
                );
                return;
              }
              if (kept.length > 0) {
                setError(
                  'Your data was deleted from the server. Some offline copies of this account could not be removed '
                    + 'from this device. Remove them under “Saved on this device” or with “Remove all offline copies '
                    + 'from this device”.',
                );
              }
              if (getAuthClient().kind === 'oidc' && getAccessContext().generation === snap.generation) {
                // The account is gone: its stored sign-in token goes too, through the session's sign-out (a durable
                // lock), never AuthClient.signOut() alone. A development user id is not a credential and stays.
                await session.signOut().catch(() =>
                  setError('Your data was deleted, but this device could not finish signing out. Sign out again.'),
                );
              }
              await loadOfflineCopies();
              await trips.reload();
            } catch (e) {
              setError(describeError(e));
            } finally {
              setBusy(false);
            }
          },
        },
      ],
    );
  };

  return (
    <Screen refreshing={pulling} onRefresh={pullToRefresh}>
      <Title>Your trips</Title>
      <Banner>Pilot build · development sign-in only. Travel times, access and bookings are not independently verified.</Banner>
      <Link href="/sos" asChild>
        <Pressable accessibilityRole="button" style={[s.button, { backgroundColor: '#b32632' }]}>
          <Text style={s.buttonText}>Emergency help / SOS</Text>
        </Pressable>
      </Link>
      <Button label="Search places" tone="secondary" onPress={() => router.push('/search')} />
      {trips.loading && !pulling && <Loading />}
      {!!trips.error && (
        <>
          <ErrorText>{trips.error}</ErrorText>
          {/* Pull-to-refresh is hard to perform with a screen reader, so a failed load also offers a button. It reloads
              directly (not as a pull) so the labelled inline Loading indicator shows instead of the RefreshControl. */}
          <Button
            label="Retry loading trips"
            tone="secondary"
            onPress={() => {
              recheckSession();
              void reloadTrips();
            }}
            disabled={trips.loading}
          />
        </>
      )}
      {trips.data?.map((t) => (
        <Card key={t.id}>
          <Body>{t.title}</Body>
          <Body muted>
            {t.start_date} → {t.end_date}
          </Body>
          <Button label="Open trip" onPress={() => router.push(`/trip/${t.id}`)} />
        </Card>
      ))}
      {trips.data?.length === 0 && <Body muted>No trips yet.</Body>}
      {!!copiesError && (
        <>
          <ErrorText>{copiesError}</ErrorText>
          {/* Copies that cannot be listed must still be deletable from the device without a connection. */}
          {offlineCopies.length === 0 && (
            <Button label="Remove all offline copies from this device" tone="danger" onPress={removeLocalCopies} />
          )}
        </>
      )}
      <OfflineCopyPrompts onRemoved={() => void loadOfflineCopies()} />
      {offlineCopies.length > 0 && (
        <Card>
          <Heading>Saved on this device</Heading>
          {trips.offline && <Body muted>No connection. These offline copies can be read without a connection.</Body>}
          <RetentionAdviceCard copies={offlineCopies} onChanged={() => void loadOfflineCopies()} />
          {offlineCopies.map((c, i) =>
            c.kind === 'locked' ? (
              <LockedCopyCard
                key={c.tripId}
                tripId={c.tripId}
                sizeBytes={c.sizeBytes}
                ordinal={offlineCopies.slice(0, i + 1).filter((x) => x.kind === 'locked').length}
                unknownOrigin={!!c.unknownOrigin}
                onRemoved={() => void loadOfflineCopies()}
                onRecovered={() => void loadOfflineCopies()}
              />
            ) : (
            <View key={c.tripId} style={{ gap: 6 }}>
              <Body>{c.title ?? 'Offline copy that cannot be read on this device'}</Body>
              <Body muted>
                {c.state === 'ok'
                  ? `Last confirmed with the server ${localTime(c.lastCheckedAt ?? c.activatedAt ?? '')}`
                  : c.state === 'interrupted'
                    ? 'Download not finished'
                    : 'Damaged: remove it and download again when online'}
              </Body>
              {c.state === 'ok' && (
                <Button label={`Open offline copy: ${c.title}`} tone="secondary" onPress={() => pushOnce(`/trip/${c.tripId}/offline`)} />
              )}
            </View>
            ),
          )}
          <Button label="Remove all offline copies from this device" tone="danger" onPress={removeLocalCopies} />
        </Card>
      )}
      <Button
        label="Import pilot itinerary (Oct 21–27, 2026)"
        hint="Imports the original screenshot itinerary exactly as provided"
        onPress={importPilot}
        disabled={busy || trips.offline}
      />
      {!!error && <ErrorText>{error}</ErrorText>}
      <Button label="Delete all my data" tone="danger" onPress={deleteMyData} disabled={busy || trips.offline} />
      <AccountPanel />
    </Screen>
  );
}
