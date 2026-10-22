import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../src/components/InvalidLink';
import { routeId } from '../../../src/lib/routeParams';
import { HistoryScreen } from '../../../src/screens/HistoryScreen';

export default function Route() {
  const tripId = routeId(useLocalSearchParams<{ tripId: string }>().tripId);
  return tripId ? <HistoryScreen tripId={tripId} /> : <InvalidLink />;
}
