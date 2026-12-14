import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Alert, View } from 'react-native';

import { api, ApiError } from '../api/client';
import type { Booking, Trip, Version } from '../api/types';
import { DayCard } from '../components/DayCard';
import { OfflineCopyPrompts } from '../components/OfflineCopyPrompts';
import { OfflinePanel } from '../components/OfflinePanel';
import { Badge, Banner, Body, Button, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';
import { usePushOnce } from '../hooks/usePushOnce';
import { STATUS_HINT, STATUS_LABEL } from '../lib/format';
import { noteTripOnServer, reconcileOneCopy, removeTripOffline } from '../offline';
import { clearSnapshot } from '../storage/cache';

type Loaded = { trip: Trip & { bookings: Booking[]; published_version_stale?: boolean }; version: Version; bookings: Booking[] };

// Live view only. Offline reading uses the user-controlled, encrypted offline copy (src/offline); no automatic,
// unencrypted copy is written any more.
export async function loadTripView(tripId: string): Promise<Loaded> {
  let trip: Trip & { bookings: Booking[]; published_version_stale?: boolean };
  try {
    trip = await api.get<Trip & { bookings: Booking[]; published_version_stale?: boolean }>(`/v1/trips/${tripId}`);
  } catch (e) {
    // A 404 is never proof of deletion (never existed here, another account, reset database, wrong server). It
    // deletes nothing; at most it starts a status check of this trip's offline copy, which removes the copy only on a
    // confirmed deletion from the server it came from and otherwise asks the user (offline/reconcile.ts). Not
    // awaited: the check can take up to its timeout and the error is shown at once.
    if (e instanceof ApiError && e.status === 404 && e.code === 'TRIP_NOT_FOUND') void reconcileOneCopy(tripId);
    throw e;
  }
  void noteTripOnServer(tripId); // seen on this server: a "keep" decision about it no longer applies
  const versionId = trip.published_version_id ?? trip.imported_version_id;
  const version = await api.get<Version>(`/v1/trips/${tripId}/versions/${versionId}`);
  return { trip, version, bookings: trip.bookings };
}

export function TripOverviewScreen({ tripId }: { tripId: string }) {
  const router = useRouter();
  const pushOnce = usePushOnce();
  const view = useLoad(() => loadTripView(tripId), [tripId]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (view.loading && !view.data) return <Screen><Loading /></Screen>;
  if (!view.data)
    return (
      <Screen>
        <ErrorText>{view.error ?? 'Not found'}</ErrorText>
        <OfflineCopyPrompts tripId={tripId} />
        {view.offline && (
          <>
            <Body muted>If you downloaded this trip for offline use, you can read that copy now.</Body>
            <Button label="Open offline copy" tone="secondary" onPress={() => pushOnce(`/trip/${tripId}/offline`)} />
          </>
        )}
      </Screen>
    );

  const { trip, version, bookings } = view.data;
  const stale = trip.published_version_stale;
  // Trust is never carried over from a plan whose fixed times changed.
  const shownStatus = version.status === 'travel_ready' && stale ? 'published_unverified' : version.status;
  const tone = shownStatus === 'travel_ready' ? 'ok' : shownStatus === 'draft' ? 'info' : 'warn';
  const shownBookings = version.approval?.bookings_snapshot ?? bookings;

  const openDraft = async () => {
    setBusy(true);
    setError(null);
    try {
      const existing = trip.open_draft_ids.at(-1);
      const draftId =
        existing ?? (await api.post<Version>(`/v1/trips/${tripId}/versions`, { base_version_id: version.id })).id;
      router.push(`/trip/${tripId}/draft/${draftId}`);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  const deleteTrip = () =>
    Alert.alert(
      'Delete this trip?',
      'Permanently deletes the trip, its original import, all versions, travelers and AI permissions from the '
        + 'server, and every copy on this device (including the offline copy). This cannot be undone.',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Delete trip',
          style: 'destructive',
          onPress: async () => {
            setBusy(true);
            try {
              await api.del(`/v1/trips/${tripId}`);
              try {
                await clearSnapshot(tripId);
              } finally {
                await removeTripOffline(tripId); // independent of the snapshot cleanup succeeding
              }
              router.replace('/');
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
    <Screen>
      <Title>{trip.title}</Title>
      <Body muted>
        {trip.start_date} → {trip.end_date} · Nevada / Utah / Arizona
      </Body>
      <View style={s.row}>
        <Badge label={STATUS_LABEL[shownStatus]} tone={tone} />
        <Badge label={`Version ${version.version_number}`} />
      </View>
      <Body muted>{STATUS_HINT[shownStatus]}</Body>
      {stale && (
        <Banner tone="danger">
          Fixed times changed after you approved this plan. Review a new draft before relying on it.
        </Banner>
      )}
      {!trip.published_version_id && (
        <Banner>Nothing is published yet. This is your original import; open a draft to review and approve it.</Banner>
      )}
      <Button label={trip.open_draft_ids.length ? 'Continue editing draft' : 'Edit itinerary (new draft)'} onPress={openDraft} disabled={busy} />
      {!!error && <ErrorText>{error}</ErrorText>}
      <View style={s.row}>
        <Button label="Travelers" tone="secondary" onPress={() => router.push(`/trip/${tripId}/travelers`)} />
        <Button label="AI permissions" tone="secondary" onPress={() => router.push(`/trip/${tripId}/consent`)} />
        <Button label="Version history" tone="secondary" onPress={() => router.push(`/trip/${tripId}/history`)} />
        <Button label="Original import" tone="secondary" onPress={() => router.push(`/trip/${tripId}/source`)} />
      </View>
      <OfflinePanel tripId={tripId} online currentVersionId={version.id} />
      <Heading>Itinerary</Heading>
      {version.content.days.map((d) => (
        <DayCard key={d.date} day={d} bookings={shownBookings} />
      ))}
      <Button label="Delete trip" tone="danger" onPress={deleteTrip} disabled={busy} />
    </Screen>
  );
}
