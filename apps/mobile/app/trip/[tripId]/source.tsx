import { useLocalSearchParams } from 'expo-router';

import { SourceScreen } from '../../../src/screens/SourceScreen';

export default function Route() {
  const { tripId } = useLocalSearchParams<{ tripId: string }>();
  return <SourceScreen tripId={tripId} />;
}
