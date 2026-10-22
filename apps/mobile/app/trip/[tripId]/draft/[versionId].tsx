import { useLocalSearchParams } from 'expo-router';

import { InvalidLink } from '../../../../src/components/InvalidLink';
import { routeId } from '../../../../src/lib/routeParams';
import { DraftScreen } from '../../../../src/screens/DraftScreen';

export default function Route() {
  const params = useLocalSearchParams<{ tripId: string; versionId: string }>();
  const tripId = routeId(params.tripId);
  const versionId = routeId(params.versionId);
  return tripId && versionId ? <DraftScreen tripId={tripId} versionId={versionId} /> : <InvalidLink />;
}
