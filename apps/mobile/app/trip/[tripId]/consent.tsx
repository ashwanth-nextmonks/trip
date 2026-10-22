import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../src/components/InvalidLink';
import { routeId } from '../../../src/lib/routeParams';
import { ConsentScreen } from '../../../src/screens/ConsentScreen';

export default function Route() {
  const tripId = routeId(useLocalSearchParams<{ tripId: string }>().tripId);
  return tripId ? <ConsentScreen tripId={tripId} /> : <InvalidLink />;
}
