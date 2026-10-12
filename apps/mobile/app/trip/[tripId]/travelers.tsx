import { useLocalSearchParams } from 'expo-router';

import { TravelersScreen } from '../../../src/screens/TravelersScreen';

export default function Route() {
  const { tripId } = useLocalSearchParams<{ tripId: string }>();
  return <TravelersScreen tripId={tripId} />;
}
