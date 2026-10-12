import { useRouter } from 'expo-router';
import { useState } from 'react';

import { api } from '../api/client';
import type { Diff, VersionSummary } from '../api/types';
import { Badge, Body, Button, Card, ErrorText, Loading, Screen, Title } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';
import { STATUS_LABEL } from '../lib/format';

export function HistoryScreen({ tripId }: { tripId: string }) {
  const router = useRouter();
  const versions = useLoad(() => api.get<VersionSummary[]>(`/v1/trips/${tripId}/versions`), [tripId]);
  const [diffs, setDiffs] = useState<Record<string, Diff>>({});
  const [error, setError] = useState<string | null>(null);

  const showDiff = async (id: string) => {
    try {
      const d = await api.get<Diff>(`/v1/trips/${tripId}/versions/${id}/diff`);
      setDiffs((x) => ({ ...x, [id]: d }));
    } catch (e) {
      setError(describeError(e));
    }
  };

  return (
    <Screen>
      <Title>Version history</Title>
      {versions.loading && <Loading />}
      {!!(versions.error || error) && <ErrorText>{versions.error ?? error}</ErrorText>}
      {[...(versions.data ?? [])].reverse().map((v) => (
        <Card key={v.id}>
          <Body>Version {v.version_number}</Body>
          <Badge label={STATUS_LABEL[v.status]} tone={v.status === 'travel_ready' ? 'ok' : 'info'} />
          <Body muted>Created {new Date(v.created_at).toLocaleString()}</Body>
          {v.published_at && <Body muted>Approved {new Date(v.published_at).toLocaleString()}</Body>}
          {v.parent_version_id && !diffs[v.id] && <Button label="Show changes" tone="secondary" onPress={() => showDiff(v.id)} />}
          {diffs[v.id]?.lines.map((l) => (
            <Body key={l}>{l}</Body>
          ))}
          {v.status === 'draft' && <Button label="Open draft" onPress={() => router.push(`/trip/${tripId}/draft/${v.id}`)} />}
        </Card>
      ))}
    </Screen>
  );
}
