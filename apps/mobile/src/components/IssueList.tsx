import { Text, View } from 'react-native';

import type { Issue } from '../api/types';
import { ACK_PROMPT, issueAction, sortIssues } from '../lib/format';
import { Body, Button, Card, s } from './ui';

// The user attests to a specific fact for these, so each item needs its own explicit tap.
const PER_ITEM = new Set(['AI_ADDED_PLACE_UNCONFIRMED', 'TZ_ARIZONA_DST_ADVISORY', 'WEEKDAY_MISMATCH']);

const SEVERITY_COLOR = { critical: '#ff8a8a', high: '#ffb38a', warning: '#ffe6a0', info: '#a7b7c6' } as const;

/** Groups repeated issue codes so 20 unknown travel times read as one item with one action. */
export function IssueList({
  issues,
  onAcknowledge,
  disabled,
}: {
  issues: Issue[];
  onAcknowledge?: (code: string, fingerprints: string[]) => void;
  disabled?: boolean;
}) {
  const groups = new Map<string, Issue[]>();
  for (const issue of sortIssues(issues)) {
    const action = issueAction(issue);
    const key = PER_ITEM.has(issue.code) ? `${issue.code}|${action}|${issue.fingerprint}` : `${issue.code}|${action}`;
    groups.set(key, [...(groups.get(key) ?? []), issue]);
  }
  if (groups.size === 0) return <Body muted>No issues.</Body>;
  return (
    <View style={{ gap: 10 }}>
      {[...groups.entries()].map(([key, group]) => {
        const first = group[0];
        const action = issueAction(first);
        return (
          <Card key={key}>
            <Text style={{ color: SEVERITY_COLOR[first.severity], fontWeight: '700' }}>
              {first.severity.toUpperCase()} · {first.code}
              {group.length > 1 ? ` ×${group.length}` : ''}
            </Text>
            {group.slice(0, 3).map((i) => (
              <Body key={i.fingerprint}>{i.message}</Body>
            ))}
            {group.length > 3 && <Body muted>…and {group.length - 3} more like this.</Body>}
            {action === 'fix' && <Text style={s.dangerText}>Must be fixed before publishing.</Text>}
            {action === 'acknowledged' && <Body muted>Acknowledged by you.</Body>}
            {action === 'info' && first.blocks_travel_ready && <Body muted>Prevents Travel-Ready status.</Body>}
            {action === 'acknowledge' && onAcknowledge && (
              <Button
                label={
                  (ACK_PROMPT[first.code] ?? 'I understand and accept this') +
                  (group.length > 1 ? ` (all ${group.length} items)` : '')
                }
                tone="secondary"
                disabled={disabled}
                onPress={() => onAcknowledge(first.code, group.map((i) => i.fingerprint))}
              />
            )}
          </Card>
        );
      })}
    </View>
  );
}
