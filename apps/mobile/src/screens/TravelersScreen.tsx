import { useState } from 'react';
import { Alert, Pressable, Switch, Text, TextInput, View } from 'react-native';

import { api } from '../api/client';
import type { Traveler } from '../api/types';
import { Banner, Body, Button, Card, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';

const PACES: Traveler['pace'][] = ['relaxed', 'moderate', 'packed', 'unknown'];
const list = (v: string) =>
  v
    .split(',')
    .map((x) => x.trim())
    .filter(Boolean);

const EMPTY = { label: '', age: '', isPet: false, mobility: '', allergies: '', diet: '', pace: 'unknown' as Traveler['pace'] };

export function TravelersScreen({ tripId }: { tripId: string }) {
  const base = `/v1/trips/${tripId}/travelers`;
  const travelers = useLoad(() => api.get<Traveler[]>(base), [tripId]);
  const [form, setForm] = useState(EMPTY);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await travelers.reload();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  const add = () =>
    run(async () => {
      const age = form.age.trim() ? Number(form.age) : null;
      if (age !== null && (!Number.isInteger(age) || age < 0 || age > 120)) throw new Error('Age must be 0–120.');
      await api.post(base, {
        label: form.label.trim(),
        age_years: age,
        is_pet: form.isPet,
        mobility_needs: list(form.mobility),
        allergies: list(form.allergies),
        diet: list(form.diet),
        pace: form.pace,
      });
      setForm(EMPTY);
    });

  return (
    <Screen>
      <Title>Travelers</Title>
      <Banner tone="info">
        Used to flag conflicts only when a verified source says a place is unsuitable. Otherwise suitability shows as
        unknown — never as “OK”. You can delete a traveler at any time; deletion is permanent.
      </Banner>
      {travelers.loading && <Loading />}
      {!!travelers.error && <ErrorText>{travelers.error}</ErrorText>}
      {travelers.data?.map((t) => (
        <Card key={t.id}>
          <Body>
            {t.label}
            {t.is_pet ? ' (pet)' : ''}
            {t.age_years !== null ? ` · age ${t.age_years}` : ''}
          </Body>
          <Body muted>Pace: {t.pace}</Body>
          {!!t.mobility_needs.length && <Body muted>Mobility: {t.mobility_needs.join(', ')}</Body>}
          {!!t.allergies.length && <Body muted>Allergies: {t.allergies.join(', ')}</Body>}
          {!!t.diet.length && <Body muted>Diet: {t.diet.join(', ')}</Body>}
          <Button label={`Delete ${t.label}`} tone="danger" disabled={busy} onPress={() =>
              Alert.alert(`Delete ${t.label}?`, 'This permanently deletes this traveler profile.', [
                { text: 'Cancel', style: 'cancel' },
                { text: 'Delete', style: 'destructive', onPress: () => run(() => api.del(`${base}/${t.id}`)) },
              ])
            } />
        </Card>
      ))}
      <Heading>Add traveler</Heading>
      <Card>
        <TextInput accessibilityLabel="Name or label" style={s.input} value={form.label} onChangeText={(label) => setForm({ ...form, label })} placeholder="Label, e.g. Adult 1 (avoid full names)" placeholderTextColor="#6f8396" />
        <TextInput accessibilityLabel="Age, optional" style={s.input} value={form.age} onChangeText={(age) => setForm({ ...form, age })} keyboardType="number-pad" placeholder="Age (optional)" placeholderTextColor="#6f8396" />
        <View style={[s.row, { alignItems: 'center' }]}>
          <Switch accessibilityLabel="This traveler is a pet" value={form.isPet} onValueChange={(isPet) => setForm({ ...form, isPet })} />
          <Body>Pet</Body>
        </View>
        <TextInput accessibilityLabel="Mobility needs, comma separated" style={s.input} value={form.mobility} onChangeText={(mobility) => setForm({ ...form, mobility })} placeholder="Mobility needs (comma separated)" placeholderTextColor="#6f8396" />
        <TextInput accessibilityLabel="Allergies, comma separated" style={s.input} value={form.allergies} onChangeText={(allergies) => setForm({ ...form, allergies })} placeholder="Allergies (comma separated)" placeholderTextColor="#6f8396" />
        <TextInput accessibilityLabel="Diet, comma separated" style={s.input} value={form.diet} onChangeText={(diet) => setForm({ ...form, diet })} placeholder="Diet (comma separated)" placeholderTextColor="#6f8396" />
        <Body muted>Pace</Body>
        <View style={s.row}>
          {PACES.map((p) => (
            <Pressable
              key={p}
              accessibilityRole="radio"
              accessibilityState={{ selected: form.pace === p }}
              onPress={() => setForm({ ...form, pace: p })}
              style={[s.badge, { backgroundColor: form.pace === p ? '#2563a8' : '#22384d', minHeight: 48, justifyContent: 'center' }]}
            >
              <Text style={s.badgeText}>{p}</Text>
            </Pressable>
          ))}
        </View>
        <Button label="Add traveler" onPress={add} disabled={busy || !form.label.trim()} />
        {!!error && <ErrorText>{error}</ErrorText>}
      </Card>
    </Screen>
  );
}
