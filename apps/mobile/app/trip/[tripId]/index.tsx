import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../src/components/InvalidLink';
import { routeId } from '../../../src/lib/routeParams';
import { TripOverviewScreen } from '../../../src/screens/TripOverviewScreen';

export default function Route() {
  const tripId = routeId(useLocalSearchParams<{ tripId: string }>().tripId);
  return tripId ? <TripOverviewScreen tripId={tripId} /> : <InvalidLink />;
}
