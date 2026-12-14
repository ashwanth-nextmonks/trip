import { useState } from 'react';

import { api } from '../api/client';
import type { ConsentGrant, ConsentTexts } from '../api/types';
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
      const [texts, status, grants] = await Promise.all([
        api.get<ConsentTexts>('/v1/meta/consent-texts'),
        api.get<Record<string, boolean>>(base),
        // null = could not be checked (said so on screen); never treated as "no earlier permissions".
        api.get<ConsentGrant[]>(`${base}/grants`).catch(() => null),
      ]);
      return { texts, status, grants };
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
  const { texts, status, grants } = data.data;
  // Consent is to a named provider. Without one (AI off on the server) there is nothing to agree to.
  const aiAvailable = !!texts.provider && texts.available !== false;
  // Grants given to a provider (or consent text) this server no longer uses: never used, but still on record until
  // withdrawn. Withdrawing works while AI is off too.
  const earlier = Array.isArray(grants) ? grants.filter((g) => !g.current) : [];
  const earlierProviders = [...new Set(earlier.map((g) => g.provider_id ?? 'unnamed earlier provider'))];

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
      {earlier.length > 0 && (
        <Card>
          <Heading>Earlier AI permissions</Heading>
          <Body>
            {`You gave AI permissions for this trip to an AI provider or consent text this server no longer uses: ${earlierProviders.join(', ')}. They are not used now.`}
          </Body>
          <Body muted>
            Withdrawing removes every AI permission for this trip, including any shown above as allowed, and discards
            AI suggestions you have not applied yet.
          </Body>
          <Button
            label="Withdraw earlier AI permissions"
            tone="danger"
            disabled={busy}
            onPress={() => run(() => api.del(`${base}/ai_edit_proposals`))}
          />
        </Card>
      )}
      {grants === null && <Body muted>Could not check for earlier AI permissions.</Body>}
      {!!error && <ErrorText>{error}</ErrorText>}
    </Screen>
  );
}
