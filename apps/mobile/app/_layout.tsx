import { Stack, useRouter } from 'expo-router';
import { useEffect } from 'react';
import { Pressable, Text } from 'react-native';

import { startupHousekeeping } from '../src/offline';

function SosHeaderButton() {
  const router = useRouter();
  return (
    <Pressable
      accessibilityRole="button"
      accessibilityLabel="Emergency help"
      onPress={() => router.push('/sos')}
      hitSlop={12}
      style={{ backgroundColor: '#b32632', paddingHorizontal: 12, paddingVertical: 6, borderRadius: 8 }}
    >
      <Text style={{ color: '#fff', fontWeight: '700' }}>SOS</Text>
    </Pressable>
  );
}

export default function Layout() {
  useEffect(() => {
    startupHousekeeping();
  }, []);
  return (
    <Stack
      screenOptions={{
        headerStyle: { backgroundColor: '#10243a' },
        headerTintColor: '#fff',
        headerRight: () => <SosHeaderButton />,
      }}
    >
      <Stack.Screen name="index" options={{ title: 'Trips' }} />
      <Stack.Screen name="trip/[tripId]/index" options={{ title: 'Itinerary' }} />
      <Stack.Screen name="trip/[tripId]/draft/[versionId]" options={{ title: 'Edit & approve' }} />
      <Stack.Screen name="trip/[tripId]/travelers" options={{ title: 'Travelers' }} />
      <Stack.Screen name="trip/[tripId]/consent" options={{ title: 'AI permissions' }} />
      <Stack.Screen name="trip/[tripId]/history" options={{ title: 'History' }} />
      <Stack.Screen name="trip/[tripId]/source" options={{ title: 'Original import' }} />
      <Stack.Screen name="search" options={{ title: 'Search places' }} />
      <Stack.Screen name="trip/[tripId]/offline" options={{ title: 'Offline copy' }} />
      <Stack.Screen name="sos" options={{ title: 'Emergency', headerRight: () => null }} />
    </Stack>
  );
}
