import { Stack } from 'expo-router';

export default function Layout() {
  return (
    <Stack screenOptions={{ headerStyle: { backgroundColor: '#10243a' }, headerTintColor: '#fff' }}>
      <Stack.Screen name="index" options={{ title: 'Trips' }} />
      <Stack.Screen name="trip/[tripId]/index" options={{ title: 'Itinerary' }} />
      <Stack.Screen name="trip/[tripId]/draft/[versionId]" options={{ title: 'Edit & approve' }} />
      <Stack.Screen name="trip/[tripId]/travelers" options={{ title: 'Travelers' }} />
      <Stack.Screen name="trip/[tripId]/consent" options={{ title: 'AI permissions' }} />
      <Stack.Screen name="trip/[tripId]/history" options={{ title: 'History' }} />
      <Stack.Screen name="trip/[tripId]/source" options={{ title: 'Original import' }} />
      <Stack.Screen name="sos" options={{ title: 'Emergency' }} />
    </Stack>
  );
}
