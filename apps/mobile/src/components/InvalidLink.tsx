import { useRouter } from 'expo-router';

import { Banner, Body, Button, Screen, Title } from './ui';

/** Shown instead of a screen when a link's ids are malformed. Nothing is fetched, cached or deleted. */
export function InvalidLink() {
  const router = useRouter();
  return (
    <Screen>
      <Title>Link not recognised</Title>
      <Banner tone="warn">This link does not point to a trip in this app. Nothing was opened or changed.</Banner>
      <Body muted>Open your trips list and choose the trip from there.</Body>
      <Button label="Go to my trips" onPress={() => router.replace('/')} />
    </Screen>
  );
}
