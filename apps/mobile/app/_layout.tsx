import { Stack, useRouter } from 'expo-router';
import { useEffect, useRef, useState } from 'react';
import { AppState, Pressable, Text, View } from 'react-native';

import { session } from '../src/auth/session';
import { useAccessContext } from '../src/auth/useAccess';
import { Loading, colors } from '../src/components/ui';
import { startupHousekeeping } from '../src/offline';
import { forgetCachedKeys } from '../src/offline/crypto';
import { clearAllPrompts } from '../src/offline/prompts';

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

/**
 * Session lifecycle (WP-OFFLINE-GAPS): the persisted identity binding is read before any private screen renders;
 * the server is asked to verify it in the background and whenever the app returns to the foreground. Whenever the
 * session generation changes (sign-out, account switch, rejection, first verification), every screen is remounted
 * (`key`), navigation returns to the trip list, questions about copies are cleared and cached offline keys are
 * dropped, so nothing decrypted for the previous identity stays on screen or in memory.
 */
export default function Layout() {
  const router = useRouter();
  const { generation } = useAccessContext();
  const [booted, setBooted] = useState(false);
  const seen = useRef<number | null>(null);

  useEffect(() => {
    let alive = true;
    (async () => {
      await session.boot();
      if (!alive) return;
      setBooted(true);
      void session.verify();
      void startupHousekeeping();
    })();
    const sub = AppState.addEventListener('change', (st) => {
      if (st === 'active') void session.verify();
    });
    return () => {
      alive = false;
      sub.remove();
    };
  }, []);

  useEffect(() => {
    if (!booted) return;
    if (seen.current === null) {
      seen.current = generation; // the generation the first screens were rendered with
      return;
    }
    if (seen.current === generation) return;
    seen.current = generation;
    clearAllPrompts();
    forgetCachedKeys();
    router.replace('/');
  }, [booted, generation, router]);

  if (!booted) {
    return (
      <View style={{ flex: 1, backgroundColor: colors.bg, justifyContent: 'center' }}>
        <Loading />
      </View>
    );
  }
  return (
    <Stack
      key={generation}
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
      <Stack.Screen name="account" options={{ title: 'Account' }} />
      <Stack.Screen name="sos" options={{ title: 'Emergency', headerRight: () => null }} />
    </Stack>
  );
}
