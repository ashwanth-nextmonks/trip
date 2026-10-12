import { useLocalSearchParams } from 'expo-router';

import { DraftScreen } from '../../../../src/screens/DraftScreen';

export default function Route() {
  const { tripId, versionId } = useLocalSearchParams<{ tripId: string; versionId: string }>();
  return <DraftScreen tripId={tripId} versionId={versionId} />;
}
