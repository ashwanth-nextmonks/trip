import { useRouter } from 'expo-router';
import { useState } from 'react';
import { View } from 'react-native';

import { api, OfflineError } from '../api/client';
import type { Booking, Trip, Version } from '../api/types';
import { DayCard } from '../components/DayCard';
import { Badge, Banner, Body, Button, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';
import { STATUS_HINT, STATUS_LABEL } from '../lib/format';
import { loadSnapshot, saveSnapshot, type TripSnapshot } from '../storage/cache';

type Loaded = TripSnapshot & { fromCache: boolean };

export async function loadTripView(tripId: string): Promise<Loaded> {
  try {
    const trip = await api.get<Trip & { bookings: Booking[]; published_version_stale?: boolean }>(`/v1/trips/${tripId}`);
    const versionId = trip.published_version_id ?? trip.imported_version_id;
    const version = await api.get<Version>(`/v1/trips/${tripId}/versions/${versionId}`);
    const snapshot = { trip, version, bookings: trip.bookings, savedAt: new Date().toISOString() };
    await saveSnapshot(snapshot);
    return { ...snapshot, fromCache: false };
  } catch (e) {
    if (e instanceof OfflineError) {
      const cached = await loadSnapshot(tripId);
      if (cached) return { ...cached, fromCache: true };
    }
    throw e;
  }
}

export function TripOverviewScreen({ tripId }: { tripId: string }) {
  const router = useRouter();
  const view = useLoad(() => loadTripView(tripId), [tripId]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (view.loading && !view.data) return <Screen><Loading /></Screen>;
  if (!view.data) return <Screen><ErrorText>{view.error ?? 'Not found'}</ErrorText></Screen>;

  const { trip, version, bookings, fromCache, savedAt } = view.data;
  const readOnly = fromCache;
  const stale = (trip as Trip & { published_version_stale?: boolean }).published_version_stale;
  const tone = version.status === 'travel_ready' ? 'ok' : version.status === 'draft' ? 'info' : 'warn';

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

  return (
    <Screen>
      <Title>{trip.title}</Title>
      <Body muted>
        {trip.start_date} → {trip.end_date} · Nevada / Utah / Arizona
      </Body>
      {fromCache && (
        <Banner tone="info">
          Offline – showing the copy saved {new Date(savedAt).toLocaleString()}. Read-only: editing, approvals and AI
          requests need a connection.
        </Banner>
      )}
      <View style={s.row}>
        <Badge label={STATUS_LABEL[version.status]} tone={tone} />
        <Badge label={`Version ${version.version_number}`} />
      </View>
      <Body muted>{STATUS_HINT[version.status]}</Body>
      {stale && (
        <Banner tone="danger">
          Fixed times changed after you approved this plan. Review a new draft before relying on it.
        </Banner>
      )}
      {!trip.published_version_id && (
        <Banner>Nothing is published yet. This is your original import; open a draft to review and approve it.</Banner>
      )}
      <Button label={trip.open_draft_ids.length ? 'Continue editing draft' : 'Edit itinerary (new draft)'} onPress={openDraft} disabled={busy || readOnly} />
      {!!error && <ErrorText>{error}</ErrorText>}
      <View style={s.row}>
        <Button label="Travelers" tone="secondary" onPress={() => router.push(`/trip/${tripId}/travelers`)} disabled={readOnly} />
        <Button label="AI permissions" tone="secondary" onPress={() => router.push(`/trip/${tripId}/consent`)} disabled={readOnly} />
        <Button label="Version history" tone="secondary" onPress={() => router.push(`/trip/${tripId}/history`)} disabled={readOnly} />
        <Button label="Original import" tone="secondary" onPress={() => router.push(`/trip/${tripId}/source`)} disabled={readOnly} />
      </View>
      <Heading>Itinerary</Heading>
      {version.content.days.map((d) => (
        <DayCard key={d.date} day={d} bookings={bookings} />
      ))}
    </Screen>
  );
}
