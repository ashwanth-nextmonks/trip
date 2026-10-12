import { issueAction, timeLabel, weekdayOf } from '../lib/format';
import { booking, issue } from '../test-utils/fixtures';

describe('format', () => {
  it('shows an unconfirmed timezone instead of guessing one', () => {
    expect(timeLabel(booking)).toBe('22:00 (timezone unconfirmed) · planned, user-provided');
  });

  it('marks approximate times and confirmed zones', () => {
    expect(timeLabel({ planned_local_time: '09:00', time_qualifier: 'approx', planned_tz: 'America/Phoenix' })).toBe(
      '~09:00 (America/Phoenix) · planned, user-provided',
    );
    expect(timeLabel({ planned_local_time: null, time_qualifier: 'unknown', planned_tz: null })).toBe('Time: not set');
  });

  it('computes weekdays from the calendar date regardless of device timezone', () => {
    expect(weekdayOf('2026-10-27')).toBe('Tuesday');
    expect(weekdayOf('2026-10-21')).toBe('Wednesday');
  });

  it('distinguishes must-fix from acknowledgeable issues', () => {
    expect(issueAction(issue({ code: 'TZ_UNRESOLVED', ackable: false }))).toBe('fix');
    expect(issueAction(issue({}))).toBe('acknowledge');
    expect(issueAction(issue({ acknowledged: true }))).toBe('acknowledged');
    expect(issueAction(issue({ blocking: false }))).toBe('info');
  });
});
