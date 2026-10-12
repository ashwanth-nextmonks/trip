import type { Booking, Issue, Stop, Trip, Validation, Version } from '../api/types';

// Mirrors the imported pilot itinerary shape. Times are the user's planned times; zones unknown.
export const booking: Booking = {
  id: 'b-flight',
  day_date: '2026-10-27',
  kind: 'flight',
  label: 'flight',
  raw_text: '22:00 flight (user-provided)',
  planned_local_time: '22:00',
  time_qualifier: 'exact',
  planned_tz: null,
  tz_status: 'unknown',
  status: 'user_declared',
  is_hard: true,
  revision: 1,
};

const stop = (stop_key: string, place_name: string): Stop => ({
  stop_key,
  place_name,
  place_status: 'unverified',
  planned_local_time: null,
  time_qualifier: 'unknown',
  planned_tz: null,
  tz_status: 'unknown',
  duration_min: null,
  time_provenance: 'none',
  note: null,
  added_by: 'import',
});

export const version: Version = {
  id: 'v1',
  version_number: 1,
  status: 'imported',
  revision: 1,
  origin: 'import',
  parent_version_id: null,
  content_sha256: 'abc',
  created_at: '2026-10-12T10:00:00+00:00',
  published_at: null,
  content: {
    start_date: '2026-10-27',
    end_date: '2026-10-27',
    days: [
      {
        date: '2026-10-27',
        day_index: 7,
        source_weekday_label: 'Monday',
        overnight: { label: null, status: 'unspecified' },
        note: null,
        booking_ids: ['b-flight'],
        stops: [stop('a', 'Horseshoe Bend'), stop('b', 'Lower Antelope Canyon')],
      },
    ],
  },
};

export const trip: Trip & { bookings: Booking[] } = {
  id: 't1',
  title: 'vegas-pilot-2026',
  start_date: '2026-10-21',
  end_date: '2026-10-27',
  published_version_id: null,
  imported_version_id: 'v1',
  open_draft_ids: [],
  bookings: [booking],
};

let n = 0;
export function issue(overrides: Partial<Issue>): Issue {
  n += 1;
  return {
    code: 'ROUTING_UNKNOWN',
    severity: 'warning',
    blocking: true,
    ackable: true,
    resolves_on_ack: false,
    blocks_travel_ready: true,
    subject: 's',
    message: `Travel time A${n} → B is unknown`,
    fingerprint: `fp-${n}`,
    acknowledged: false,
    ...overrides,
  };
}

export function validation(overrides: Partial<Validation>): Validation {
  return {
    version_id: 'v2',
    revision: 3,
    content_sha256: 'sha',
    issues: [],
    publishable: true,
    publish_blockers: [],
    travel_ready: false,
    travel_ready_blocker_count: 12,
    ...overrides,
  };
}
