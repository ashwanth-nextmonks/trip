import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../src/components/InvalidLink';
import { routeId } from '../../../src/lib/routeParams';
import { SourceScreen } from '../../../src/screens/SourceScreen';

export default function Route() {
  const tripId = routeId(useLocalSearchParams<{ tripId: string }>().tripId);
  return tripId ? <SourceScreen tripId={tripId} /> : <InvalidLink />;
}
