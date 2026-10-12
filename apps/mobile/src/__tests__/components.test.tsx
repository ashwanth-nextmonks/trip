import { fireEvent, render, screen } from '@testing-library/react-native';
import { Alert } from 'react-native';

import { DayCard } from '../components/DayCard';
import { IssueList } from '../components/IssueList';
import { PublishPanel } from '../components/PublishPanel';
import { booking, issue, validation, version } from '../test-utils/fixtures';

describe('DayCard', () => {
  it('renders unknowns as unknown and fixed times as locked', () => {
    render(<DayCard day={version.content.days[0]} bookings={[booking]} />);
    expect(screen.getByText(/Travel time: Unknown/)).toBeTruthy();
    expect(screen.getByText('Fixed time (user-declared) · reservation not verified')).toBeTruthy();
    expect(screen.getAllByText('Unverified place')).toHaveLength(2);
    expect(screen.getAllByText('Not linked to a catalog place')).toHaveLength(2);
    expect(screen.getByText(/your import says Monday; the calendar says Tuesday/)).toBeTruthy();
    expect(screen.getByLabelText(/Fixed time, cannot be changed by edits: flight/)).toBeTruthy();
    expect(screen.queryByText(/\d+\s*(min|hr|hours)\b/i)).toBeNull();
  });
});

describe('IssueList', () => {
  it('groups repeated issues and offers acknowledgement only when allowed', () => {
    const onAck = jest.fn();
    render(
      <IssueList
        onAcknowledge={onAck}
        issues={[
          issue({ fingerprint: 'r1' }),
          issue({ fingerprint: 'r2' }),
          issue({ code: 'TZ_UNRESOLVED', severity: 'high', ackable: false, fingerprint: 't1', message: 'No zone' }),
        ]}
      />,
    );
    expect(screen.getByText(/ROUTING_UNKNOWN ×2/)).toBeTruthy();
    expect(screen.getByText('Must be fixed before publishing.')).toBeTruthy();
    fireEvent.press(screen.getByText('I understand these travel times are unknown. (all 2 items)'));
    expect(onAck).toHaveBeenCalledWith('ROUTING_UNKNOWN', ['r1', 'r2']);
  });
});

describe('PublishPanel', () => {
  it('cannot publish while blockers remain', () => {
    const onApprove = jest.fn();
    render(<PublishPanel validation={validation({ publish_blockers: ['x'], publishable: false })} onApprove={onApprove} />);
    const btn = screen.getByRole('button', { name: 'Approve and publish' });
    expect(btn.props.accessibilityState.disabled).toBe(true);
    fireEvent.press(btn);
    expect(onApprove).not.toHaveBeenCalled();
  });

  it('requires an explicit confirmation and states the unverified outcome', () => {
    const onApprove = jest.fn();
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => {});
    render(<PublishPanel validation={validation({})} onApprove={onApprove} />);
    expect(screen.getByText(/Published – Unverified/)).toBeTruthy();
    fireEvent.press(screen.getByRole('button', { name: 'Approve and publish' }));
    expect(onApprove).not.toHaveBeenCalled(); // pressing only opens the confirmation
    const buttons = alert.mock.calls[0][2] ?? [];
    buttons.find((b) => b.text === 'Approve and publish')?.onPress?.();
    expect(onApprove).toHaveBeenCalledTimes(1);
  });
});
