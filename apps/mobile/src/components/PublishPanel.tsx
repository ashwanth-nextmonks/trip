import { Alert, Text } from 'react-native';

import type { Validation } from '../api/types';
import { Body, Button, Card, Heading, s } from './ui';

/** Explicit approval step. Publishing is only offered when the server says no blockers remain. */
export function PublishPanel({
  validation,
  disabled,
  onApprove,
}: {
  validation: Validation;
  disabled?: boolean;
  onApprove: () => void;
}) {
  const blockers = validation.publish_blockers.length;
  const outcome = validation.travel_ready ? 'Travel-Ready' : 'Published – Unverified';

  const confirm = () =>
    Alert.alert(
      'Approve this itinerary?',
      validation.travel_ready
        ? 'All checks passed with verified sources. It will be published as Travel-Ready.'
        : `It will be published as "${outcome}": ${validation.travel_ready_blocker_count} item(s) such as travel ` +
            'times, conditions or reservations are not verified. Fixed times are never changed by publishing.',
      [
        { text: 'Cancel', style: 'cancel' },
        { text: 'Approve and publish', onPress: onApprove },
      ],
    );

  return (
    <Card>
      <Heading>Approve</Heading>
      {blockers > 0 ? (
        <Text style={s.dangerText} accessibilityRole="alert">
          {blockers} blocking issue(s) must be fixed or acknowledged before you can publish.
        </Text>
      ) : (
        <Body>Ready for your approval. It will be published as: {outcome}.</Body>
      )}
      {!validation.travel_ready && (
        <Body muted>
          Travel-Ready needs verified travel times, conditions and reservations, which are not connected yet.
        </Body>
      )}
      <Button
        label="Approve and publish"
        hint="Opens a confirmation. Nothing is published until you confirm."
        onPress={confirm}
        disabled={disabled || blockers > 0}
      />
    </Card>
  );
}
