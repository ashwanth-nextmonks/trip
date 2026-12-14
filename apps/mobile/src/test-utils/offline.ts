// Shared builders for offline-package tests (fake server parts, manifest and IO).
import { createHash } from 'crypto';

import { ApiError } from '../api/client';
import { currentServer, type Io, type ServerIdentity } from '../offline/package';
import type { Manifest, PartName } from '../offline/types';

export const TRIP = '3f2b8c1e-9a4d-4e2f-8b6a-1c2d3e4f5a6b';
export const OTHER = '9b8a7c6d-1e2f-4a3b-8c9d-0e1f2a3b4c5d';
export const NOW = new Date('2026-10-22T08:00:00Z');
/** Synthetic server database id sent in manifests and status answers by default. */
export const INSTANCE = 'synthetic-instance-1';
const sha = (t: string) => createHash('sha256').update(t, 'utf8').digest('hex');
const bytes = (t: string) => Buffer.byteLength(t, 'utf8');

export function parts(
  variant = 'a',
  tripId = TRIP,
  opts: { status?: string; stale?: boolean; conflicting?: boolean; instance?: string | null } = {},
) {
  const itinerary = {
    trip: { id: tripId, title: 'vegas-pilot-2026', start_date: '2026-10-21', end_date: '2026-10-27' },
    version: { id: 'v2', number: 2, status: opts.status ?? 'published_unverified', approved: true, content_sha256: 'x', published_at: '2026-10-21T00:00:00+00:00' },
    itinerary: {
      start_date: '2026-10-21',
      end_date: '2026-10-27',
      days: [1, 2].map((n) => ({
        date: `2026-10-2${n}`, day_index: n, source_weekday_label: null, overnight: { label: null, status: 'unspecified' },
        note: n === 2 ? `Day note ${variant}` : null, booking_ids: [],
        stops: [{ stop_key: `s${n}`, place_name: n === 1 ? 'Harry Reid International Airport' : 'Hoover Dam', place_id: n === 2 ? 'p1' : null,
          place_status: 'unverified', planned_local_time: null, time_qualifier: 'unknown', planned_tz: null, tz_status: 'unknown', duration_min: null, note: null }],
      })),
    },
    validation: {
      issues: [
        { code: 'BUFFER_BEFORE_BOOKING_UNKNOWN', severity: 'warning', blocking: false, message: 'Cannot verify there is enough time → unknown', fingerprint: 'f1', acknowledged: true },
        { code: 'ROUTING_UNKNOWN', severity: 'info', blocking: false, message: 'Travel time unknown', fingerprint: 'f2', acknowledged: false },
        { code: 'ROUTING_UNKNOWN', severity: 'info', blocking: false, message: 'Travel time unknown', fingerprint: 'f3', acknowledged: false },
      ],
      publish_blocker_count: 0,
      travel_ready: false,
    },
    published_version_stale: opts.stale ?? false,
    travel_times: 'unknown',
    live_conditions: 'not_included',
  };
  const fact = (id: string, key: string, value: unknown, checked: string, expires: string | null) => ({
    id, key, value, value_status: 'known', claim_status: 'verified', freshness: 'fresh', checked_at: checked, expires_at: expires, evidence: 'x',
    source: { url: 'https://example.org', title: `${key} page`, publisher: null, retrieved_at: checked },
  });
  const places = {
    places: [{
      id: 'p1', name: 'Hoover Dam', type: 'landmark', verification_status: 'unverified', coordinates: null,
      facts: {
        visitor_info: { status: 'known', facts: [fact('f1', 'visitor_info', 'Tours run daily', '2026-10-20T00:00:00+00:00', '2026-10-27T00:00:00+00:00')] },
        trail_status: { status: 'known', facts: [fact('f2', 'trail_status', 'open', '2026-10-14T00:00:00+00:00', '2026-10-21T00:00:00+00:00')] },
        road_access: { status: 'known', facts: [fact('f3', 'road_access', 'paved', '2026-10-20T00:00:00+00:00', '2026-10-26T00:00:00+00:00')] },
        no_expiry: { status: 'known', facts: [fact('f4', 'no_expiry', 'something', '2026-10-20T00:00:00+00:00', null)] },
        ...(opts.conflicting
          ? { hours: { status: 'conflicting', facts: [fact('f5', 'hours', '9-5', '2026-10-20T00:00:00+00:00', '2026-10-26T00:00:00+00:00'),
              fact('f6', 'hours', '24h', '2026-10-20T00:00:00+00:00', '2026-10-26T00:00:00+00:00')] } }
          : {}),
      },
    }],
    unlinked_stops: [{ day_index: 1, place_name: 'Harry Reid International Airport' }],
    fact_policy: 'x',
  };
  const bookings = {
    fixed_times: [{ id: 'b1', day_date: '2026-10-21', kind: 'flight', label: 'arrival flight', raw_text: '15:00 arrival flight conf ABC123456', planned_local_time: '15:00',
      time_qualifier: 'exact', planned_tz: 'America/Los_Angeles', tz_status: 'user_confirmed', status: 'user_declared' }],
    fixed_times_source: 'approval_snapshot',
    reservations: [{ id: 'r1', kind: 'lodging', property_name: 'Synthetic Canyon Lodge', locality: 'Kanab', region_code: 'UT',
      check_in_date: '2026-10-24', check_out_date: '2026-10-25', confirmation_masked: '****1234', status: 'unmatched', linked_place_name: null }],
    verification: 'not_verified_with_providers',
  };
  const text: Record<PartName, string> = { itinerary: JSON.stringify(itinerary), places: JSON.stringify(places), bookings: JSON.stringify(bookings) };
  const entries = (['itinerary', 'places', 'bookings'] as PartName[]).map((name) => ({
    name, sha256: sha(text[name]), bytes: bytes(text[name]), media_type: 'application/json', private: name === 'bookings',
  }));
  const manifest: Manifest = {
    format: 'trip-offline-package/1', package_id: sha(entries.map((e) => e.sha256).join()), trip_id: tripId, title: 'vegas-pilot-2026',
    trip_start_date: '2026-10-21', trip_end_date: '2026-10-27',
    version_id: 'v2', version_number: 2, version_status: opts.status ?? 'published_unverified', generated_at: NOW.toISOString(), parts: entries,
    total_bytes: entries.reduce((n, e) => n + e.bytes, 0), contains_live_conditions: false,
    maps: { status: 'not_included', reason: 'No licensed offline map provider is configured.' },
    audio: { status: 'not_included', reason: 'No approved narration.' },
  };
  // null = a server from before migration 0006, which sends no instance id at all.
  const instance = opts.instance === undefined ? INSTANCE : opts.instance;
  if (instance !== null) manifest.server_instance_id = instance;
  return { manifest, text };
}

export type Fake = Io & {
  /** Set when built with an explicit `server`: the identity `downloadAs` (test-utils/session) downloads as. */
  asServer?: ServerIdentity;
  calls: string[]; fail?: (name: PartName, n: number) => Error | null; free: number | null; current: ReturnType<typeof parts>; onPart?: () => Promise<void> };

/**
 * `server` defaults to the verified session binding, as for a real download (it throws LOCKED when the session is
 * not verified). An explicit `server` without an instance id gets the default synthetic INSTANCE.
 */
export function fakeIo(variant = 'a', tripId = TRIP, opts: { instance?: string | null; server?: ServerIdentity } = {}): Fake {
  const io: Fake = {
    ...(opts.server ? { asServer: { serverInstanceId: INSTANCE, ...opts.server } } : {}),
    calls: [],
    free: 10 * 1024 ** 3,
    current: parts(variant, tripId, { instance: opts.instance }),
    getManifest: async () => io.current.manifest,
    getPart: async (_t, packageId, name) => {
      io.calls.push(name);
      await io.onPart?.();
      const err = io.fail?.(name, io.calls.length);
      if (err) throw err;
      if (packageId !== io.current.manifest.package_id) throw new ApiError(409, 'PACKAGE_CHANGED', 'changed');
      return io.current.text[name];
    },
    freeBytes: async () => io.free,
    now: () => NOW,
    server: () => (opts.server ? { serverInstanceId: INSTANCE, ...opts.server } : currentServer()),
  };
  return io;
}

