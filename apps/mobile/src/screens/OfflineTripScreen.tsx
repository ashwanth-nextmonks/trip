import { useRouter } from 'expo-router';
import { useEffect, useState } from 'react';
import { Alert, AppState, Text, View } from 'react-native';

import { LockedCopyCard } from '../components/LockedCopyCard';
import { OfflineCopyPrompts } from '../components/OfflineCopyPrompts';
import { Badge, Banner, Body, Button, Card, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { useLoad } from '../hooks/useLoad';
import { STATUS_LABEL, localDate, localTime } from '../lib/format';
import { offlineStore, removeTripOffline } from '../offline';
import { OfflinePackageError, copyAge, factIsCurrent, isVolatileFact, loadOfflineTrip, lockedCopyInfo } from '../offline/package';
import type { FixedTime, OfflineDay, OfflineFact, OfflineIssue, OfflinePlace, OfflineTrip } from '../offline/types';

const timeText = (t: string | null, tz: string | null, tzStatus: string) =>
  t ? `${t} ${tz ? `(${tz}${tzStatus === 'user_confirmed' ? '' : ', unconfirmed'})` : '(timezone unconfirmed)'}` : 'No time set';

/** "Now" that moves on: re-evaluated when the app returns to the foreground and every minute, so expiries apply. */
function useNow(): Date {
  const [now, setNow] = useState(() => new Date());
  useEffect(() => {
    const sub = AppState.addEventListener('change', (st) => st === 'active' && setNow(new Date()));
    const timer = setInterval(() => setNow(new Date()), 60_000);
    return () => {
      sub.remove();
      clearInterval(timer);
    };
  }, []);
  return now;
}

function DaySection({ day, fixed }: { day: OfflineDay; fixed: FixedTime[] }) {
  return (
    <Card>
      <Heading>{`Day ${day.day_index} · ${day.date}`}</Heading>
      {fixed.map((b) => (
        <Body key={b.id}>
          {`🔒 ${b.label}: ${timeText(b.planned_local_time, b.planned_tz, b.tz_status)} · ${b.status === 'verified' ? 'verified' : 'not verified with the provider'}`}
        </Body>
      ))}
      {day.stops.length === 0 && <Body muted>No stops.</Body>}
      {day.stops.map((stop) => (
        <View key={stop.stop_key} style={{ gap: 2 }}>
          <Body>{stop.place_name}</Body>
          <Body muted>
            {[
              stop.planned_local_time ? timeText(stop.planned_local_time, stop.planned_tz, stop.tz_status) : null,
              stop.place_id ? 'Linked to catalog place' : 'Not linked to a catalog place',
              stop.note ? `Note: ${stop.note}` : null,
            ].filter(Boolean).join(' · ')}
          </Body>
        </View>
      ))}
      <Body muted>Travel time between stops: Unknown (no routing provider)</Body>
      <Body muted>{`Overnight: ${day.overnight.label ?? 'Not specified'}`}</Body>
      {!!day.note && <Body muted>{`Day note: ${day.note}`}</Body>}
    </Card>
  );
}

function sourceText(f: OfflineFact): string {
  return f.source ? `${f.source.title ?? f.source.publisher ?? f.source.url}` : 'no source';
}

function FactLine({ name, f, now }: { name: string; f: OfflineFact; now: Date }) {
  if (!factIsCurrent(f, now)) {
    return (
      <Body muted>
        {`${name}: Unknown${f.expires_at ? ` (source check expired ${localDate(f.expires_at)})` : ''} · source: ${sourceText(f)}`}
      </Body>
    );
  }
  const value = typeof f.value === 'string' ? f.value : JSON.stringify(f.value);
  return (
    <Body muted>
      {`${name}: ${value} · ${f.claim_status} · as checked ${localTime(f.checked_at)} by ${sourceText(f)} · recheck due ${localDate(f.expires_at!)}` +
        (isVolatileFact(f.key) ? ' · Not live: conditions may have changed since it was checked.' : '')}
    </Body>
  );
}

function PlaceCard({ p, now }: { p: OfflinePlace; now: Date }) {
  return (
    <Card>
      <Body>{p.name}</Body>
      <View style={s.row}>
        <Badge label={p.type.replace(/_/g, ' ')} />
        <Badge label={p.verification_status === 'verified' ? 'Verified place' : 'Unverified place'} tone={p.verification_status === 'verified' ? 'ok' : 'warn'} />
      </View>
      <Body muted>{p.coordinates ? `Coordinates: ${p.coordinates.lat}, ${p.coordinates.lon} (sourced)` : 'Coordinates: not available (no verified source)'}</Body>
      {Object.entries(p.facts).map(([key, group]) => {
        const name = key.replace(/_/g, ' ');
        if (group.status === 'conflicting') {
          return <Body key={key} muted>{`${name}: Sources disagree; treat as unknown.`}</Body>;
        }
        return group.facts.map((f) => <FactLine key={f.id} name={name} f={f} now={now} />);
      })}
    </Card>
  );
}

function Checks({ issues, savedAt }: { issues: OfflineIssue[]; savedAt: string }) {
  const groups = new Map<string, { issue: OfflineIssue; count: number }>();
  for (const i of issues) {
    const k = `${i.code}|${i.message}`;
    const g = groups.get(k);
    if (g) g.count += 1;
    else groups.set(k, { issue: i, count: 1 });
  }
  if (groups.size === 0) return null;
  return (
    <>
      <Heading>Checks</Heading>
      <Body muted>{`Recorded when this copy was saved (${localTime(savedAt)}); not re-checked offline.`}</Body>
      {[...groups.values()].map(({ issue, count }) => (
        <Body key={`${issue.code}|${issue.message}`} muted>
          {`${issue.severity.toUpperCase()}${issue.acknowledged ? ' (acknowledged)' : ''}: ${issue.message}${count > 1 ? ` (×${count})` : ''}`}
        </Body>
      ))}
    </>
  );
}

export function OfflineTripView({ trip, now }: { trip: OfflineTrip; now: Date }) {
  const { manifest, itinerary, places, bookings } = trip;
  const age = copyAge(trip, now);
  const byDay = (date: string) => bookings.fixed_times.filter((b) => b.day_date === date);
  // Badges come from the verified itinerary part, and trust is never carried over from a device copy.
  const status = itinerary.version.status === 'travel_ready' ? 'published_unverified' : itinerary.version.status;
  const blockers = itinerary.validation.issues.filter((i) => i.blocking && !i.acknowledged);
  return (
    <>
      <Title>{itinerary.trip.title}</Title>
      <Body muted>{`${itinerary.trip.start_date} → ${itinerary.trip.end_date}`}</Body>
      <View style={s.row}>
        <Badge label="Offline copy" />
        <Badge label={STATUS_LABEL[status as keyof typeof STATUS_LABEL] ?? status} tone={itinerary.version.approved ? 'info' : 'warn'} />
        <Badge label={`Version ${itinerary.version.number}`} />
      </View>
      <Banner tone={age.stale ? 'warn' : 'info'}>
        {`Saved on this device · last confirmed with the server ${localTime(age.since)}.` +
          (age.stale ? ' This copy may be out of date; reconnect and refresh before relying on it.' : '')}
      </Banner>
      <Banner tone="warn">
        No live conditions: weather, road, park and closure status are not included, and travel times are unknown. Saved
        place facts were checked at the times shown and may have changed; check official sources before relying on them.
      </Banner>
      {itinerary.published_version_stale && (
        <Banner tone="danger">Fixed times changed after you approved this plan. Review it online before relying on this copy.</Banner>
      )}
      {!itinerary.version.approved && <Banner tone="warn">Not approved: this is your original import, not a published plan.</Banner>}
      {blockers.length > 0 && <Body muted>{`${blockers.length} open blocking check(s) were recorded when this copy was saved.`}</Body>}

      <Heading>Itinerary</Heading>
      {itinerary.itinerary.days.map((d) => (
        <DaySection key={d.date} day={d} fixed={byDay(d.date)} />
      ))}

      <Checks issues={itinerary.validation.issues} savedAt={manifest.generated_at} />

      <Heading>Saved places</Heading>
      <Body muted>Facts are shown only until their source check expires; after that they read “Unknown”.</Body>
      {places.places.length === 0 && <Body muted>No stops are linked to catalog places yet.</Body>}
      {places.places.map((p) => (
        <PlaceCard key={p.id} p={p} now={now} />
      ))}
      {places.unlinked_stops.length > 0 && (
        <Body muted>{`Not linked to a catalog place: ${places.unlinked_stops.map((u) => u.place_name).join(', ')}`}</Body>
      )}

      <Heading>Your bookings (private)</Heading>
      <Body muted>Stored encrypted on this device. Not verified with hotels, airlines or tour operators.</Body>
      {bookings.fixed_times.map((b) => (
        <Card key={b.id}>
          <Body>{`🔒 ${b.label} · ${b.day_date}`}</Body>
          <Body muted>{timeText(b.planned_local_time, b.planned_tz, b.tz_status)}</Body>
        </Card>
      ))}
      {bookings.reservations.map((r) => (
        <Card key={r.id}>
          <Body>{`🏨 ${r.property_name}`}</Body>
          <Body muted>
            {[r.locality, r.check_in_date && `${r.check_in_date} → ${r.check_out_date ?? '?'}`, r.confirmation_masked && `Confirmation ${r.confirmation_masked}`]
              .filter(Boolean)
              .join(' · ')}
          </Body>
        </Card>
      ))}
      {bookings.fixed_times.length === 0 && bookings.reservations.length === 0 && <Body muted>No bookings saved.</Body>}

      <Body muted>{`Maps: ${manifest.maps.reason} Audio: ${manifest.audio.reason}`}</Body>
    </>
  );
}

/** Size of the locked copy (read without decrypting); nothing else about it is known to this screen. */
function LockedTrip({ tripId, onRemoved, onRecovered }: { tripId: string; onRemoved: () => void; onRecovered: () => void }) {
  const [size, setSize] = useState<number | null>(null);
  const [unknownOrigin, setUnknownOrigin] = useState(false);
  useEffect(() => {
    let alive = true;
    // Only this trip's stored size and rows: nothing is decrypted, not even other (readable) copies.
    lockedCopyInfo(offlineStore, tripId)
      .then((c) => {
        if (!alive) return;
        setSize(c?.sizeBytes ?? null);
        setUnknownOrigin(!!c?.unknownOrigin);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [tripId]);
  return <LockedCopyCard tripId={tripId} sizeBytes={size} unknownOrigin={unknownOrigin} onRemoved={onRemoved} onRecovered={onRecovered} />;
}

export function OfflineTripScreen({ tripId }: { tripId: string }) {
  const router = useRouter();
  const view = useLoad(() => loadOfflineTrip(offlineStore, tripId), [tripId]);
  const now = useNow();
  const [error, setError] = useState<string | null>(null);

  const remove = () =>
    Alert.alert('Remove offline copy?', 'Deletes this trip’s itinerary, places and private bookings from this device. The trip on the server is not changed.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Remove',
        style: 'destructive',
        onPress: async () => {
          try {
            await removeTripOffline(tripId);
            router.replace('/');
          } catch (e) {
            setError(e instanceof OfflinePackageError ? e.message : e instanceof Error ? e.message : String(e));
          }
        },
      },
    ]);

  if (view.loading && !view.data) return <Screen><Loading /></Screen>;
  const result = view.data;
  return (
    <Screen>
      <OfflineCopyPrompts tripId={tripId} onRemoved={() => router.replace('/')} />
      {!result ? (
        <ErrorText>{view.error ?? 'The offline copy could not be opened.'}</ErrorText>
      ) : result.status === 'none' ? (
        <Body>No offline copy of this trip is saved on this device.</Body>
      ) : result.status === 'corrupt' ? (
        <ErrorText>The offline copy failed its integrity check and is not shown. Remove it and download it again when online.</ErrorText>
      ) : result.status === 'locked' ? (
        <LockedTrip tripId={tripId} onRemoved={() => router.replace('/')} onRecovered={() => void view.reload()} />
      ) : result.status === 'error' ? (
        <ErrorText>{`The offline copy could not be opened: ${result.message}`}</ErrorText>
      ) : (
        <OfflineTripView trip={result.trip} now={now} />
      )}
      {!!error && <ErrorText>{error}</ErrorText>}
      {/* A failed read (database busy, keystore unavailable) is offered a retry and never removed automatically; the
          user can still remove the copy (after confirming), so private data stays deletable even if the error persists. */}
      {(!result || result.status === 'error') && <Button label="Try again" onPress={view.reload} />}
      {result?.status !== 'none' && result?.status !== 'locked' && <Button label="Remove offline copy" tone="danger" onPress={remove} />}
      <Text style={s.muted}>Emergency help stays available offline from the SOS button; it opens your phone’s dialer and never contacts anyone by itself.</Text>
    </Screen>
  );
}
