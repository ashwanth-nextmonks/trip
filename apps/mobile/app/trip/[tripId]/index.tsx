import { useLocalSearchParams } from 'expo-router';

import { TripOverviewScreen } from '../../../src/screens/TripOverviewScreen';

export default function Route() {
  const { tripId } = useLocalSearchParams<{ tripId: string }>();
  return <TripOverviewScreen tripId={tripId} />;
}
