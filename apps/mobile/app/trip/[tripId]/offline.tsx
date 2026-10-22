import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../src/components/InvalidLink';
import { routeId } from '../../../src/lib/routeParams';
import { OfflineTripScreen } from '../../../src/screens/OfflineTripScreen';

export default function Route() {
  const tripId = routeId(useLocalSearchParams<{ tripId: string }>().tripId);
  return tripId ? <OfflineTripScreen tripId={tripId} /> : <InvalidLink />;
}
