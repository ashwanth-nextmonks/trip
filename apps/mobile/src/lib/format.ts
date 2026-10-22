import type { Booking, Issue, Stop, VersionStatus } from '../api/types';

export const UNKNOWN = 'Unknown';

export function timeLabel(item: Pick<Stop | Booking, 'planned_local_time' | 'time_qualifier' | 'planned_tz'>): string {
  if (!item.planned_local_time) return 'Time: not set';
  const approx = item.time_qualifier === 'approx' ? '~' : '';
  const zone = item.planned_tz ?? 'timezone unconfirmed';
  return `${approx}${item.planned_local_time} (${zone}) · planned, user-provided`;
}

export const STATUS_LABEL: Record<VersionStatus, string> = {
  imported: 'Original import',
  draft: 'Draft',
  published_unverified: 'Published – Unverified',
  travel_ready: 'Travel-Ready',
  rejected: 'Rejected',
  superseded: 'Superseded',
};

export const STATUS_HINT: Record<VersionStatus, string> = {
  imported: 'Exactly what you imported. Read-only.',
  draft: 'Not published. Edit, review issues, then approve.',
  published_unverified:
    'You approved this plan, but drive times, conditions or bookings are not verified by a source.',
  travel_ready: 'Every check passed with verified, unexpired sources.',
  rejected: 'You rejected this draft.',
  superseded: 'Replaced by a newer published version.',
};

export function weekdayOf(isoDate: string): string {
  // Parse as a calendar date, independent of the device timezone.
  const [y, m, d] = isoDate.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d)).toLocaleDateString('en-US', { weekday: 'long', timeZone: 'UTC' });
}

const SEVERITY_ORDER = { critical: 0, high: 1, warning: 2, info: 3 } as const;

export function sortIssues(issues: Issue[]): Issue[] {
  return [...issues].sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity]);
}

export function issueAction(issue: Issue): 'fix' | 'acknowledge' | 'acknowledged' | 'info' {
  if (!issue.blocking) return 'info';
  if (issue.acknowledged) return 'acknowledged';
  return issue.ackable ? 'acknowledge' : 'fix';
}

export const ACK_RESOLUTION: Record<string, string> = {
  WEEKDAY_MISMATCH: 'calendar_date_confirmed',
  TZ_ARIZONA_DST_ADVISORY: 'operator_clock_confirmed',
  AI_ADDED_PLACE_UNCONFIRMED: 'place_confirmed_by_user',
};

export const ACK_PROMPT: Record<string, string> = {
  WEEKDAY_MISMATCH: 'I checked my confirmations: the calendar date is correct.',
  TZ_ARIZONA_DST_ADVISORY: 'I confirmed with the operator which clock this time uses.',
  ROUTING_UNKNOWN: 'I understand these travel times are unknown.',
  BUFFER_BEFORE_BOOKING_UNKNOWN: 'I understand the time to reach this booking cannot be checked.',
  TIME_AFTER_BOOKING_UNKNOWN: 'I understand this may conflict with the fixed time before it.',
  AI_ADDED_PLACE_UNCONFIRMED: 'I confirm this is a real place I intend to visit.',
};

export const ZONE_CHOICES = [
  { zone: 'America/Los_Angeles', label: 'Pacific (Las Vegas)' },
  { zone: 'America/Denver', label: 'Mountain, observes DST (Utah, Navajo Nation)' },
  { zone: 'America/Phoenix', label: 'Arizona time, no DST (most of Arizona)' },
] as const;

/** A stored instant in the device's local time with its zone (e.g. "Oct 22, 2026, 12:04 AM PDT"); UTC fallback. */
export function localTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  try {
    return d.toLocaleString(undefined, {
      year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
    });
  } catch {
    return `${iso.replace('T', ' ').slice(0, 16)} UTC`;
  }
}

/** A stored instant as a local calendar date (e.g. "Oct 22, 2026"); UTC fallback. */
export function localDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  try {
    return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  } catch {
    return iso.slice(0, 10);
  }
}
