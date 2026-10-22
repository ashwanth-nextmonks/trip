import { useState } from 'react';
import { Text, TextInput, View } from 'react-native';

import { api } from '../api/client';
import type { PlaceSearchResult, PlaceSuggestion } from '../api/types';
import { Badge, Banner, Body, Button, Card, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { describeError } from '../hooks/useLoad';

// Name-match strength only; never a probability that this is the place the traveller means.
const NAME_MATCH = { high: 'exact', medium: 'close', low: 'partial' } as const;

function SuggestionCard({ item }: { item: PlaceSuggestion }) {
  const where = item.within.map((w) => (w.verified ? w.name : `${w.name} (unverified)`)).join(' · ');
  const acc = item.accommodation;
  const address = acc ? [acc.street, acc.locality, acc.region_code].filter(Boolean).join(', ') : '';
  return (
    <Card>
      <Body>{item.canonical_name}</Body>
      <View style={s.row}>
        <Badge label={`Name match: ${NAME_MATCH[item.confidence]}`} />
        <Badge label={item.place_type.replace(/_/g, ' ')} />
        {item.record_status === 'candidate' && <Badge label="Unconfirmed catalog entry" tone="warn" />}
        <Badge label={item.verification_status === 'verified' ? 'Verified place' : 'Unverified place'} tone={item.verification_status === 'verified' ? 'ok' : 'warn'} />
      </View>
      {!!where && <Body muted>In: {where}</Body>}
      {acc && (
        <Body muted>
          Address: {address || 'unknown'}
          {address && acc.verification_status !== 'verified' ? ' (unverified)' : ''}
        </Body>
      )}
      {item.sources.length > 0 ? (
        item.sources.map((src) => (
          <Text key={`${src.url}-${src.retrieved_at}`} style={s.muted}>
            Source: {src.title ?? src.publisher ?? src.url} (checked {src.retrieved_at.slice(0, 10)}; supports {src.supports.join(', ')})
          </Text>
        ))
      ) : (
        <Body muted>Source: none recorded for this entry</Body>
      )}
    </Card>
  );
}

export function PlaceSearchScreen() {
  const [text, setText] = useState('');
  const [result, setResult] = useState<PlaceSearchResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    const q = text.trim();
    if (!q) return;
    setBusy(true);
    setError(null);
    try {
      setResult(await api.get<PlaceSearchResult>(`/v1/places/search?include_candidates=true&q=${encodeURIComponent(q)}`));
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Screen>
      <Title>Search places</Title>
      <Body muted>Search the curated catalog by name, alias, landmark, hotel or airport code. Results are suggestions; nothing is chosen for you.</Body>
      <TextInput
        accessibilityLabel="Place name to search"
        style={s.input}
        value={text}
        onChangeText={setText}
        onSubmitEditing={run}
        returnKeyType="search"
        placeholder="e.g. Zion, Hoover Dam, LAS"
        placeholderTextColor="#6f8396"
        maxLength={200}
      />
      <Button label="Search" onPress={run} disabled={busy || !text.trim()} />
      {busy && <Loading />}
      {!!error && <ErrorText>{error}</ErrorText>}
      {result && (
        <View accessibilityLiveRegion="polite" style={{ gap: 12 }}>
          {result.disambiguation.required && (
            <Banner tone="warn">
              {[...result.disambiguation.reasons, result.disambiguation.check.length ? `Check: ${result.disambiguation.check.join(', ')}.` : '']
                .filter(Boolean)
                .join(' ')}
            </Banner>
          )}
          {result.outcome === 'weak' && <Body muted>Only partial matches. Check carefully.</Body>}
          {result.suggestions.length === 0 ? (
            <Body muted>No catalog place matches. The app does not guess places it has no source for.</Body>
          ) : (
            <>
              <Heading>
                {result.suggestions.length} possible match{result.suggestions.length === 1 ? '' : 'es'}
                {result.disambiguation.required ? ': choose carefully' : ''}
              </Heading>
              {result.suggestions.map((item) => (
                <SuggestionCard key={item.place_id} item={item} />
              ))}
            </>
          )}
        </View>
      )}
    </Screen>
  );
}
