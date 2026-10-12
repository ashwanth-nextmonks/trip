import { Text } from 'react-native';

import { api } from '../api/client';
import type { RawImport } from '../api/types';
import { Badge, Body, Card, ErrorText, Loading, Screen, Title } from '../components/ui';
import { useLoad } from '../hooks/useLoad';

export function SourceScreen({ tripId }: { tripId: string }) {
  const raw = useLoad(() => api.get<RawImport[]>(`/v1/trips/${tripId}/raw-imports`), [tripId]);
  return (
    <Screen>
      <Title>Original import</Title>
      <Body muted>Kept exactly as provided. Edits never change it.</Body>
      {raw.loading && <Loading />}
      {!!raw.error && <ErrorText>{raw.error}</ErrorText>}
      {raw.data?.map((r) => (
        <Card key={r.id}>
          <Body>{r.source_label}</Body>
          <Badge label={r.intact ? 'Integrity check passed' : 'Integrity check FAILED'} tone={r.intact ? 'ok' : 'danger'} />
          <Body muted>SHA-256 {r.payload_sha256}</Body>
          <Body muted>Imported {new Date(r.imported_at).toLocaleString()}</Body>
          <Text selectable style={{ color: '#d6e2ec', fontFamily: 'monospace', fontSize: 12 }}>
            {r.payload_text}
          </Text>
        </Card>
      ))}
    </Screen>
  );
}
