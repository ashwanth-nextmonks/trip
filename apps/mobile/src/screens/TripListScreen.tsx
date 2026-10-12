import { Link, useRouter } from 'expo-router';
import { useState } from 'react';
import { Pressable, Text } from 'react-native';

import { api } from '../api/client';
import type { Trip } from '../api/types';
import { Banner, Body, Button, Card, ErrorText, Loading, Screen, Title, s } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';

export function TripListScreen() {
  const router = useRouter();
  const trips = useLoad(() => api.get<Trip[]>('/v1/trips'), []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const importPilot = async () => {
    setBusy(true);
    setError(null);
    try {
      const trip = await api.post<Trip>('/v1/trips/import-pilot-fixture');
      router.push(`/trip/${trip.id}`);
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Screen>
      <Title>Your trips</Title>
      <Banner>Pilot build · development sign-in only. Travel times, access and bookings are not independently verified.</Banner>
      <Link href="/sos" asChild>
        <Pressable accessibilityRole="button" style={[s.button, { backgroundColor: '#b32632' }]}>
          <Text style={s.buttonText}>Emergency help / SOS</Text>
        </Pressable>
      </Link>
      {trips.loading && <Loading />}
      {!!trips.error && <ErrorText>{trips.error}</ErrorText>}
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
      <Button
        label="Import pilot itinerary (Oct 21–27, 2026)"
        hint="Imports the original screenshot itinerary exactly as provided"
        onPress={importPilot}
        disabled={busy || trips.offline}
      />
      {!!error && <ErrorText>{error}</ErrorText>}
    </Screen>
  );
}
