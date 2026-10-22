import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../src/components/InvalidLink';
import { routeId } from '../../../src/lib/routeParams';
import { TravelersScreen } from '../../../src/screens/TravelersScreen';

export default function Route() {
  const tripId = routeId(useLocalSearchParams<{ tripId: string }>().tripId);
  return tripId ? <TravelersScreen tripId={tripId} /> : <InvalidLink />;
}
