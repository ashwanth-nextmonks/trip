import { useRouter } from 'expo-router';
import { useState } from 'react';
import { Alert, Pressable, Text, TextInput, View } from 'react-native';

import { api, ApiError } from '../api/client';
import type { AiStatus, Booking, Diff, Proposal, Validation, Version } from '../api/types';
import { IssueList } from '../components/IssueList';
import { PublishPanel } from '../components/PublishPanel';
import { Badge, Banner, Body, Button, Card, ErrorText, Heading, Loading, Screen, Title, s } from '../components/ui';
import { describeError, useLoad } from '../hooks/useLoad';
import { ACK_RESOLUTION, STATUS_LABEL, timeLabel, ZONE_CHOICES } from '../lib/format';

type DraftData = {
  version: Version;
  validation: Validation;
  diff: Diff;
  bookings: Booking[];
  consents: Record<string, boolean>;
  // null = the server's AI status could not be read; the AI option stays off, the rule editor is unaffected.
  ai: AiStatus | null;
};

const AI_OFF = 'AI assistant is turned off on this server. The rule-based editor still works.';
const AI_BUDGET = 'The AI assistant has reached its usage limit for this month. The rule-based editor still works.';
const AI_UNKNOWN = 'AI status unknown. The rule-based editor still works.';

/** Why the AI option is unavailable, or null when it may be used. */
function aiBlockedReason(ai: AiStatus | null): string | null {
  if (!ai) return AI_UNKNOWN;
  if (ai.status === 'available') return null;
  if (ai.message) return ai.message;
  return ai.status === 'budget_exhausted' ? AI_BUDGET : ai.status === 'disabled' ? AI_OFF : AI_UNKNOWN;
}

/** User-facing text for an AI refusal, with side effects decided by the caller. */
function aiRefusal(e: unknown): { message: string; turnOff: boolean } | null {
  if (!(e instanceof ApiError)) return null;
  if (e.code === 'AI_RATE_LIMITED') {
    const wait = e.detail.retry_after_s;
    const seconds = typeof wait === 'number' && Number.isFinite(wait) && wait > 0 ? Math.ceil(wait) : null;
    return {
      message: seconds ? `Too many AI requests; try again in ${seconds} seconds.` : 'Too many AI requests; try again shortly.',
      turnOff: false,
    };
  }
  if (e.code === 'AI_PROPOSER_UNAVAILABLE') {
    const reason = e.detail.reason;
    return { message: e.message, turnOff: reason === 'disabled' || reason === 'budget_exhausted' };
  }
  return null;
}

async function loadDraft(tripId: string, versionId: string): Promise<DraftData> {
  const base = `/v1/trips/${tripId}`;
  const [version, validation, diff, bookings, consents, ai] = await Promise.all([
    api.get<Version>(`${base}/versions/${versionId}`),
    api.get<Validation>(`${base}/versions/${versionId}/validation`),
    api.get<Diff>(`${base}/versions/${versionId}/diff`),
    api.get<Booking[]>(`${base}/bookings`),
    api.get<Record<string, boolean>>(`${base}/consents`),
    api.get<AiStatus>('/v1/meta/ai').catch(() => null),
  ]);
  return { version, validation, diff, bookings, consents, ai };
}

export function DraftScreen({ tripId, versionId }: { tripId: string; versionId: string }) {
  const router = useRouter();
  const view = useLoad(() => loadDraft(tripId, versionId), [tripId, versionId]);
  const [text, setText] = useState('');
  const [proposer, setProposer] = useState<'rule' | 'ai'>('rule');
  const [proposal, setProposal] = useState<Proposal | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [newStop, setNewStop] = useState({ day: '', name: '' });
  // Set when the server refuses AI for everyone (turned off / monthly budget used) during this visit.
  const [aiOffNotice, setAiOffNotice] = useState<string | null>(null);

  if (view.loading && !view.data) return <Screen><Loading /></Screen>;
  if (!view.data) return <Screen><ErrorText>{view.error ?? 'Not found'}</ErrorText></Screen>;
  const { version, validation, diff, bookings, consents, ai } = view.data;
  const aiBlocked = aiOffNotice ?? aiBlockedReason(ai);
  const activeProposer = aiBlocked ? 'rule' : proposer;
  const editable = version.status === 'draft' && !view.offline;
  const base = `/v1/trips/${tripId}`;

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await view.reload();
    } catch (e) {
      setError(describeError(e));
    } finally {
      setBusy(false);
    }
  };

  const ops = (list: Record<string, unknown>[]) =>
    run(() => api.post(`${base}/versions/${versionId}/ops`, { expected_revision: version.revision, ops: list }));

  const ask = () =>
    run(async () => {
      setProposal(
        await api
          .post<Proposal>(`${base}/versions/${versionId}/proposals`, {
            text,
            proposer: activeProposer,
            expected_revision: version.revision,
          })
          .catch((e: unknown) => {
            const refusal = aiRefusal(e);
            if (!refusal) throw e;
            setProposer('rule'); // back to the rule-based editor; the typed text is kept
            if (refusal.turnOff) setAiOffNotice(refusal.message);
            throw new Error(refusal.message);
          }),
      );
    });

  const applyProposal = (p: Proposal) =>
    run(async () => {
      await api.post(`${base}/proposals/${p.id}/apply`, { expected_revision: version.revision });
      setProposal(null);
      setText('');
    });

  const discardProposal = (p: Proposal) =>
    run(async () => {
      if (p.status === 'pending') await api.post(`${base}/proposals/${p.id}/reject`);
      setProposal(null);
    });

  const acknowledge = (code: string, fingerprints: string[]) =>
    run(() =>
      api.post(`${base}/versions/${versionId}/acknowledgements`, {
        fingerprints,
        resolution: ACK_RESOLUTION[code] ?? 'acknowledged',
      }),
    );

  const confirmZone = (b: Booking, zone: string, label: string) =>
    Alert.alert(
      'Confirm the clock for this time?',
      `"${b.label}" at ${b.planned_local_time} will be recorded as ${label} (${zone}). Only confirm this if your ` +
        'ticket, booking or the operator says so. The time and date themselves are not changed.',
      [
        { text: 'Cancel', style: 'cancel' },
        {
          text: 'Confirm',
          onPress: () =>
            run(() =>
              api.post(`${base}/bookings/${b.id}/timezone`, { iana_zone: zone, expected_revision: b.revision, confirm: true }),
            ),
        },
      ],
    );

  const publish = () =>
    run(async () => {
      await api.post(`${base}/versions/${versionId}/publish`, {
        approve: true,
        expected_revision: validation.revision,
        content_sha256: validation.content_sha256,
      });
      router.replace(`/trip/${tripId}`);
    });

  const rejectDraft = () =>
    Alert.alert('Discard this draft?', 'The draft is kept in history as rejected. Nothing is published.', [
      { text: 'Cancel', style: 'cancel' },
      {
        text: 'Discard draft',
        style: 'destructive',
        onPress: () =>
          run(async () => {
            await api.post(`${base}/versions/${versionId}/reject`, { expected_revision: version.revision });
            router.replace(`/trip/${tripId}`);
          }),
      },
    ]);

  const move = (dayDate: string, index: number, delta: number) => {
    const day = version.content.days.find((d) => d.date === dayDate);
    if (!day) return;
    const keys = day.stops.map((x) => x.stop_key);
    const target = index + delta;
    if (target < 0 || target >= keys.length) return;
    [keys[index], keys[target]] = [keys[target], keys[index]];
    ops([{ op: 'reorder_day', day_date: dayDate, stop_keys: keys }]);
  };

  const addStop = () => {
    const day = version.content.days.find((d) => d.day_index === Number(newStop.day));
    if (!day || !newStop.name.trim()) {
      setError('Enter a valid day number and a place name.');
      return;
    }
    ops([{ op: 'add_stop', day_date: day.date, place_name: newStop.name.trim() }]);
    setNewStop({ day: '', name: '' });
  };

  return (
    <Screen>
      <Title>Draft · version {version.version_number}</Title>
      <View style={s.row}>
        <Badge label={STATUS_LABEL[version.status]} />
        <Badge label={`Revision ${version.revision}`} />
      </View>
      {!editable && <Banner tone="info">This version is read-only ({STATUS_LABEL[version.status]}).</Banner>}
      {!!error && <ErrorText>{error}</ErrorText>}

      <Heading>Ask for a change</Heading>
      <Card>
        <Body muted>Examples: “skip Horseshoe Bend”, “move Coral Pink Sand Dunes to day 5”, “add Diner to day 3”.</Body>
        <TextInput
          accessibilityLabel="Describe the change you want"
          style={s.input}
          value={text}
          onChangeText={setText}
          placeholder="Describe a change"
          placeholderTextColor="#6f8396"
          editable={editable}
          multiline
        />
        <View style={s.row}>
          {(['rule', 'ai'] as const).map((p) => {
            const off = p === 'ai' && !!aiBlocked;
            const label = p === 'rule' ? 'Rule-based (no AI)' : 'AI assistant';
            return (
              <Pressable
                key={p}
                accessibilityRole="radio"
                accessibilityLabel={label}
                accessibilityHint={off ? (aiBlocked ?? undefined) : undefined}
                accessibilityState={{ selected: activeProposer === p, disabled: off }}
                disabled={off}
                onPress={() => setProposer(p)}
                style={[
                  s.badge,
                  { backgroundColor: off ? '#1a2632' : activeProposer === p ? '#2563a8' : '#22384d', minHeight: 48, justifyContent: 'center' },
                ]}
              >
                <Text style={[s.badgeText, off && { color: '#7d8b97' }]}>{label}</Text>
              </Pressable>
            );
          })}
        </View>
        {!!aiBlocked && <Body muted>{aiBlocked}</Body>}
        {!aiBlocked && !!ai?.display_name && (
          // Name who answers (the server's consent name), so the test double is never presented as a real assistant.
          <Body muted>AI assistant: {ai.display_name}</Body>
        )}
        {activeProposer === 'ai' && !consents.ai_edit_proposals && (
          <>
            <Banner>The AI assistant needs your permission first.</Banner>
            <Button label="Review AI permissions" tone="secondary" onPress={() => router.push(`/trip/${tripId}/consent`)} />
          </>
        )}
        <Button
          label="Preview change"
          hint="Shows the proposed change. Nothing is changed until you apply it."
          onPress={ask}
          disabled={!editable || busy || text.trim().length < 2 || (activeProposer === 'ai' && !consents.ai_edit_proposals)}
        />
      </Card>

      {proposal && (
        <Card>
          <Heading>Proposed change ({proposal.proposer === 'mock_ai' ? 'AI suggestion' : 'rule-based'})</Heading>
          {proposal.messages.map((m) => (
            <Body key={m} muted>
              {m}
            </Body>
          ))}
          {proposal.preview.error && <ErrorText>{proposal.preview.error.message}</ErrorText>}
          {proposal.preview.diff?.lines.map((l) => (
            <Body key={l}>{l}</Body>
          ))}
          {proposal.preview.validation && (
            <Body muted>
              After this change: {proposal.preview.validation.publish_blockers.length} blocking issue(s).
            </Body>
          )}
          <View style={s.row}>
            {proposal.status === 'pending' && (
              <Button label="Apply to draft" onPress={() => applyProposal(proposal)} disabled={busy} />
            )}
            <Button label="Discard" tone="secondary" onPress={() => discardProposal(proposal)} disabled={busy} />
          </View>
        </Card>
      )}

      <Heading>Fixed times</Heading>
      {bookings.map((b) => (
        <Card key={b.id}>
          <Body>🔒 {b.label} · {b.day_date}</Body>
          <Body muted>{timeLabel(b)}</Body>
          <Body muted>Original text: “{b.raw_text}”</Body>
          {b.planned_local_time && b.tz_status !== 'user_confirmed' && (
            <View style={{ gap: 6 }}>
              <Body>Which clock does this time use?</Body>
              {ZONE_CHOICES.map((z) => (
                <Button key={z.zone} label={z.label} tone="secondary" disabled={!editable || busy} onPress={() => confirmZone(b, z.zone, z.label)} />
              ))}
            </View>
          )}
        </Card>
      ))}

      <Heading>Stops</Heading>
      {version.content.days.map((d) => (
        <Card key={d.date}>
          <Body>
            Day {d.day_index} · {d.date}
          </Body>
          {d.stops.map((stop, i) => (
            <View key={stop.stop_key} style={{ gap: 4, paddingVertical: 4 }}>
              <Body>
                {stop.place_name}
                {stop.added_by === 'mock_ai' ? ' (AI suggestion)' : ''}
              </Body>
              <View style={s.row}>
                <Button label="Up" tone="secondary" disabled={!editable || busy || i === 0} onPress={() => move(d.date, i, -1)} hint={`Move ${stop.place_name} earlier`} />
                <Button label="Down" tone="secondary" disabled={!editable || busy || i === d.stops.length - 1} onPress={() => move(d.date, i, 1)} hint={`Move ${stop.place_name} later`} />
                <Button label="Remove" tone="danger" disabled={!editable || busy} onPress={() => ops([{ op: 'remove_stop', stop_key: stop.stop_key }])} hint={`Remove ${stop.place_name}`} />
              </View>
            </View>
          ))}
        </Card>
      ))}
      <Card>
        <Body>Add a stop (it stays unverified until a source confirms it)</Body>
        <TextInput accessibilityLabel="Day number" style={s.input} keyboardType="number-pad" value={newStop.day} onChangeText={(day) => setNewStop((x) => ({ ...x, day }))} placeholder="Day number (1–7)" placeholderTextColor="#6f8396" editable={editable} />
        <TextInput accessibilityLabel="Place name" style={s.input} value={newStop.name} onChangeText={(name) => setNewStop((x) => ({ ...x, name }))} placeholder="Place name" placeholderTextColor="#6f8396" editable={editable} />
        <Button label="Add stop" onPress={addStop} disabled={!editable || busy} />
      </Card>

      <Heading>Changes in this draft</Heading>
      <Card>
        {diff.lines.map((l) => (
          <Body key={l}>{l}</Body>
        ))}
      </Card>

      <Heading>Checks</Heading>
      <IssueList issues={validation.issues} onAcknowledge={acknowledge} disabled={!editable || busy} />

      <PublishPanel validation={validation} disabled={!editable || busy} onApprove={publish} />
      {editable && <Button label="Discard draft" tone="secondary" onPress={rejectDraft} disabled={busy} />}
    </Screen>
  );
}
