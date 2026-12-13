import { useState } from 'react';

import { api } from '../api/client';
import type { ConsentTexts } from '../api/types';
import { Banner, Body, Button, Card, ErrorText, Heading, Loading, Screen, Title } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';

const AI_OFF_MESSAGE = 'AI assistant is turned off on this server. The rule-based editor still works.';

const TITLES: Record<string, string> = {
  ai_edit_proposals: 'Let the AI assistant propose itinerary edits',
  share_profiles_with_ai: 'Share traveler needs with the AI assistant',
};

export function ConsentScreen({ tripId }: { tripId: string }) {
  const base = `/v1/trips/${tripId}/consents`;
  const data = useLoad(
    async () => {
      const [texts, status] = await Promise.all([
        api.get<ConsentTexts>('/v1/meta/consent-texts'),
        api.get<Record<string, boolean>>(base),
      ]);
      return { texts, status };
    },
    [tripId],
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await data.reload();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  if (data.loading && !data.data) return <Screen><Loading /></Screen>;
  if (!data.data) return <Screen><ErrorText>{data.error}</ErrorText></Screen>;
  const { texts, status } = data.data;
  // Consent is to a named provider. Without one (AI off on the server) there is nothing to agree to.
  const aiAvailable = !!texts.provider && texts.available !== false;

  return (
    <Screen>
      <Title>AI permissions</Title>
      <Banner tone="info">
        Off by default. The rule-based editor works without AI. Nothing the AI suggests is applied or published without
        your approval.
      </Banner>
      {!!texts.provider && <Body>AI provider: {texts.provider.display_name}</Body>}
      {!aiAvailable && <Banner>{AI_OFF_MESSAGE}</Banner>}
      {Object.entries(texts.scopes).map(([scope, { text, sha256, available }]) => {
        const granted = !!status[scope];
        const blocked = scope === 'share_profiles_with_ai' && !status.ai_edit_proposals;
        const canAllow = aiAvailable && available && !!text && !!sha256;
        return (
          <Card key={scope}>
            <Heading>{TITLES[scope] ?? scope}</Heading>
            {text ? <Body>{text}</Body> : <Body muted>Consent text not available while the AI assistant is off.</Body>}
            <Body muted>Status: {granted ? 'Allowed' : 'Not allowed'}</Body>
            {granted ? (
              <Button label="Revoke" tone="danger" disabled={busy} onPress={() => run(() => api.del(`${base}/${scope}`))} />
            ) : !canAllow ? null : (
              <Button
                label="Allow"
                disabled={busy || blocked}
                hint={blocked ? 'Allow AI edit proposals first' : undefined}
                onPress={() =>
                  run(() => api.post(base, { scope, policy_version: texts.policy_version, consent_text_sha256: sha256 }))
                }
              />
            )}
          </Card>
        );
      })}
      {!!error && <ErrorText>{error}</ErrorText>}
    </Screen>
  );
}
