import { useLocalSearchParams } from 'expo-router';

import { ConsentScreen } from '../../../src/screens/ConsentScreen';

export default function Route() {
  const { tripId } = useLocalSearchParams<{ tripId: string }>();
  return <ConsentScreen tripId={tripId} />;
}
