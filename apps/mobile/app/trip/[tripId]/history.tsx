import { useLocalSearchParams } from 'expo-router';

import { HistoryScreen } from '../../../src/screens/HistoryScreen';

export default function Route() {
  const { tripId } = useLocalSearchParams<{ tripId: string }>();
  return <HistoryScreen tripId={tripId} />;
}
