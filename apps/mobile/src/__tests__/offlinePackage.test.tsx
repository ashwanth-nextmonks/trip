import { createHash } from 'crypto';

import { render, screen } from '@testing-library/react-native';

import { ApiError, OfflineError } from '../api/client';
import { destroyKey, open, seal, sha256Hex, utf8Length } from '../offline/crypto';
import { memoryStore } from '../offline/memoryStore';
import {
  copyAge,
  downloadPackage,
  factIsCurrent,
  isVolatileFact,
  listCopies,
  loadOfflineTrip,
  removeAll,
  removeTrip,
  STORAGE_RESERVE_BYTES,
  sweep,
  type Io,
} from '../offline/package';
import type { Manifest, PartName } from '../offline/types';
import { OfflineTripView } from '../screens/OfflineTripScreen';

import golden from './fixtures/offline_golden.json';

const TRIP = '3f2b8c1e-9a4d-4e2f-8b6a-1c2d3e4f5a6b';
const OTHER = '9b8a7c6d-1e2f-4a3b-8c9d-0e1f2a3b4c5d';
const NOW = new Date('2026-10-22T08:00:00Z');
const sha = (t: string) => createHash('sha256').update(t, 'utf8').digest('hex');
const bytes = (t: string) => Buffer.byteLength(t, 'utf8');

function parts(variant = 'a', tripId = TRIP, opts: { status?: string; stale?: boolean; conflicting?: boolean } = {}) {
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
  return { manifest, text };
}

type Fake = Io & { calls: string[]; fail?: (name: PartName, n: number) => Error | null; free: number | null; current: ReturnType<typeof parts>; onPart?: () => Promise<void> };

function fakeIo(variant = 'a', tripId = TRIP): Fake {
  const io: Fake = {
    calls: [],
    free: 10 * 1024 ** 3,
    current: parts(variant, tripId),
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
  };
  return io;
}

async function loaded(store = memoryStore(), io = fakeIo()) {
  await downloadPackage(store, io, TRIP);
  const l = await loadOfflineTrip(store, TRIP);
  if (l.status !== 'ok') throw new Error(`not loaded: ${l.status}`);
  return l.trip;
}

afterEach(async () => {
  await destroyKey(TRIP);
  await destroyKey(OTHER);
});

describe('checksums match the server byte for byte', () => {
  it('JS hashing of server canonical JSON (non-ASCII) equals the Python hash', async () => {
    expect(await sha256Hex(golden.text)).toBe(golden.sha256);
    expect(utf8Length(golden.text)).toBe(golden.bytes);
  });
});

describe('offline package download', () => {
  it('downloads, verifies, seals everything including the title, and activates', async () => {
    const store = memoryStore();
    const res = await downloadPackage(store, fakeIo(), TRIP);
    expect(res).toMatchObject({ status: 'activated', resumed: 0, repaired: false });
    const stored = JSON.stringify([...store.rows.values()]) + [...store.parts.values()].join();
    for (const plain of ['Synthetic Canyon Lodge', 'Hoover', 'vegas-pilot-2026', '****1234']) expect(stored).not.toContain(plain);
    const t = await loadOfflineTrip(store, TRIP);
    expect(t.status === 'ok' && t.trip.bookings.reservations[0].confirmation_masked).toBe('****1234');
  });

  it('a second download of unchanged content only refreshes the check time', async () => {
    const store = memoryStore();
    const io = fakeIo();
    await downloadPackage(store, io, TRIP);
    const before = [...store.rows.values()][0].last_checked_at;
    io.calls.length = 0;
    io.now = () => new Date(NOW.getTime() + 3_600_000);
    expect((await downloadPackage(store, io, TRIP)).status).toBe('up_to_date');
    expect(io.calls).toEqual([]);
    expect([...store.rows.values()][0].last_checked_at).not.toBe(before);
  });

  it('an interrupted download keeps the working copy and resumes verified parts', async () => {
    const store = memoryStore();
    const io = fakeIo('a');
    await downloadPackage(store, io, TRIP);
    const oldId = io.current.manifest.package_id;
    io.current = parts('b');
    io.fail = (name) => (name === 'places' ? new OfflineError('Network request failed') : null);
    await expect(downloadPackage(store, io, TRIP)).rejects.toBeInstanceOf(OfflineError);
    const still = await loadOfflineTrip(store, TRIP);
    expect(still.status === 'ok' && still.trip.manifest.package_id).toBe(oldId);
    io.fail = undefined;
    io.calls.length = 0;
    expect(await downloadPackage(store, io, TRIP)).toMatchObject({ status: 'activated', resumed: 1 });
    expect(io.calls).toEqual(['places', 'bookings']);
    expect((await store.getPackages(TRIP)).map((r) => r.state)).toEqual(['active']);
  });

  it('rejects a part that fails its checksum and keeps the old copy', async () => {
    const store = memoryStore();
    const io = fakeIo();
    await downloadPackage(store, io, TRIP);
    io.current = parts('b');
    io.current.text.bookings = io.current.text.bookings.replace('Synthetic', 'Tampered');
    await expect(downloadPackage(store, io, TRIP)).rejects.toMatchObject({ code: 'CHECKSUM_MISMATCH' });
    const still = await loadOfflineTrip(store, TRIP);
    expect(still.status === 'ok' && still.trip.itinerary.itinerary.days[1].note).toBe('Day note a');
  });

  it('checks storage before writing anything, including a reported 0 bytes', async () => {
    for (const free of [STORAGE_RESERVE_BYTES - 1, 0]) {
      const store = memoryStore();
      const io = fakeIo();
      io.free = free;
      await expect(downloadPackage(store, io, TRIP)).rejects.toMatchObject({ code: 'INSUFFICIENT_STORAGE' });
      expect(store.rows.size).toBe(0);
      expect(io.calls).toEqual([]);
    }
  });

  it.each(['database or disk is full (code 13 SQLITE_FULL)', 'ENOSPC: no space left on device'])(
    'a full disk during writing is a storage problem and keeps the copy: %s',
    async (message) => {
      const store = memoryStore();
      const io = fakeIo('a');
      await downloadPackage(store, io, TRIP);
      io.current = parts('b');
      const original = store.putPart;
      store.putPart = async () => {
        throw new Error(message);
      };
      await expect(downloadPackage(store, io, TRIP)).rejects.toMatchObject({ code: 'INSUFFICIENT_STORAGE' });
      store.putPart = original;
      const still = await loadOfflineTrip(store, TRIP);
      expect(still.status === 'ok' && still.trip.itinerary.itinerary.days[1].note).toBe('Day note a');
    },
  );

  it('other write errors are not mislabelled as storage problems', async () => {
    const store = memoryStore();
    store.putPart = async () => {
      throw new Error('constraint failed');
    };
    await expect(downloadPackage(store, fakeIo(), TRIP)).rejects.toThrow('constraint failed');
  });

  it('restarts automatically once when the trip changes mid-download', async () => {
    const store = memoryStore();
    const io = fakeIo('a');
    let changed = false;
    io.fail = (name) => {
      if (name === 'places' && !changed) {
        changed = true;
        io.current = parts('changed');
      }
      return null;
    };
    const res = await downloadPackage(store, io, TRIP);
    expect(res.status).toBe('activated');
    const t = await loadOfflineTrip(store, TRIP);
    expect(t.status === 'ok' && t.trip.itinerary.itinerary.days[1].note).toBe('Day note changed');
  });

  it.each([
    ['wrong format', (m: Manifest) => ({ ...m, format: 'other/1' })],
    ['another trip', (m: Manifest) => ({ ...m, trip_id: 'someone-else' })],
    ['claims live data', (m: Manifest) => ({ ...m, contains_live_conditions: true })],
    ['bad hash', (m: Manifest) => ({ ...m, parts: m.parts.map((p) => ({ ...p, sha256: 'xyz' })) })],
    ['missing part', (m: Manifest) => ({ ...m, parts: m.parts.slice(1) })],
    ['NaN size', (m: Manifest) => ({ ...m, total_bytes: Number.NaN })],
    ['no end date', (m: Manifest) => ({ ...m, trip_end_date: '' })],
  ])('refuses an invalid manifest: %s', async (_name, mutate) => {
    const store = memoryStore();
    const io = fakeIo();
    io.getManifest = async () => mutate(io.current.manifest) as Manifest;
    await expect(downloadPackage(store, io, TRIP)).rejects.toMatchObject({ code: 'INVALID_MANIFEST' });
    expect(store.rows.size).toBe(0);
  });

  it('never shows a tampered stored copy', async () => {
    const store = memoryStore();
    await downloadPackage(store, fakeIo(), TRIP);
    const [k, v] = [...store.parts.entries()][0];
    store.parts.set(k, v.slice(0, -6) + (v.endsWith('AAAAAA') ? 'BBBBBB' : 'AAAAAA'));
    expect((await loadOfflineTrip(store, TRIP)).status).toBe('corrupt');
  });

  it('a ciphertext moved into another slot does not open (bound to trip, package and part)', async () => {
    const sealed = await seal(TRIP, 'pkg', 'bookings', 'secret');
    expect(await open(TRIP, 'pkg', 'bookings', sealed)).toBe('secret');
    await expect(open(TRIP, 'pkg', 'itinerary', sealed)).rejects.toThrow();
    await expect(open(TRIP, 'other-pkg', 'bookings', sealed)).rejects.toThrow();
  });
});

describe('self-repair and serialisation', () => {
  it('a copy whose key was lost is detected, purged and downloaded again (never "up to date")', async () => {
    const store = memoryStore();
    const io = fakeIo();
    await downloadPackage(store, io, TRIP);
    await destroyKey(TRIP); // e.g. restored from backup without the keystore
    expect((await loadOfflineTrip(store, TRIP)).status).toBe('corrupt');
    expect((await listCopies(store))[0].state).toBe('damaged');
    const res = await downloadPackage(store, io, TRIP);
    expect(res).toMatchObject({ status: 'activated', repaired: true });
    expect((await loadOfflineTrip(store, TRIP)).status).toBe('ok');
  });

  it('removal during a download is refused instead of leaving orphaned parts', async () => {
    const store = memoryStore();
    const io = fakeIo();
    let removal: Promise<unknown> | null = null;
    io.onPart = async () => {
      removal ??= removeTrip(store, TRIP).catch((e) => e);
    };
    await downloadPackage(store, io, TRIP);
    expect(await removal).toMatchObject({ code: 'BUSY' });
    expect((await loadOfflineTrip(store, TRIP)).status).toBe('ok');
  });

  it('a second concurrent download is refused, not interleaved', async () => {
    const store = memoryStore();
    const io = fakeIo();
    let second: Promise<unknown> | null = null;
    io.onPart = async () => {
      second ??= downloadPackage(store, io, TRIP).catch((e) => e);
    };
    await downloadPackage(store, io, TRIP);
    expect(await second).toMatchObject({ code: 'BUSY' });
    expect(store.parts.size).toBe(3);
  });

  it('remove-all is refused while a download runs, so it cannot be undone by that download', async () => {
    const store = memoryStore();
    const io = fakeIo();
    let attempt: Promise<unknown> | null = null;
    io.onPart = async () => {
      attempt ??= removeAll(store).catch((e) => e);
    };
    await downloadPackage(store, io, TRIP);
    expect(await attempt).toMatchObject({ code: 'BUSY' });
  });

  it('a part cannot be written once its package row is gone', async () => {
    const store = memoryStore();
    expect(await store.putPart(TRIP, 'nope', 'itinerary', 'x')).toBe(false);
    expect(store.parts.size).toBe(0);
  });
});

describe('removal, retention and reconciliation', () => {
  it('removing a trip deletes its data and destroys its key', async () => {
    const store = memoryStore();
    await downloadPackage(store, fakeIo(), TRIP);
    const leftovers = [...store.parts.entries()];
    await removeTrip(store, TRIP);
    expect(store.rows.size + store.parts.size).toBe(0);
    for (const [k, payload] of leftovers) {
      const [, pkg, name] = k.split('|');
      await expect(open(TRIP, pkg, name, payload)).rejects.toThrow(); // crypto-shredded
    }
  });

  it('remove-all empties the store and destroys every key', async () => {
    const store = memoryStore();
    await downloadPackage(store, fakeIo('a', TRIP), TRIP);
    await downloadPackage(store, fakeIo('a', OTHER), OTHER);
    const leftovers = [...store.parts.entries()];
    await removeAll(store);
    expect(store.rows.size + store.parts.size).toBe(0);
    for (const [k, payload] of leftovers) {
      const [t, pkg, name] = k.split('|');
      await expect(open(t, pkg, name, payload)).rejects.toThrow();
    }
  });

  it('remove-all still destroys keys when the database cleanup fails', async () => {
    const store = memoryStore();
    await downloadPackage(store, fakeIo(), TRIP);
    const [k, payload] = [...store.parts.entries()][0];
    store.deleteAll = async () => {
      throw new Error('database or disk is full');
    };
    await expect(removeAll(store)).rejects.toThrow();
    const [, pkg, name] = k.split('|');
    await expect(open(TRIP, pkg, name, payload)).rejects.toThrow();
  });

  it('copies are removed 30 days after the trip ends', async () => {
    const store = memoryStore();
    await downloadPackage(store, fakeIo(), TRIP);
    expect(await sweep(store, new Date('2026-11-26T00:00:00Z'))).toEqual([]); // end 10-27 + 30 days
    expect(await sweep(store, new Date('2026-11-28T12:00:00Z'))).toEqual([TRIP]);
    expect(store.rows.size + store.parts.size).toBe(0);
  });

  it('copies of trips that no longer exist on the server are removed', async () => {
    const store = memoryStore();
    await downloadPackage(store, fakeIo('a', TRIP), TRIP);
    await downloadPackage(store, fakeIo('a', OTHER), OTHER);
    expect(await sweep(store, NOW, [OTHER])).toEqual([TRIP]);
    expect((await listCopies(store)).map((c) => c.tripId)).toEqual([OTHER]);
  });

  it('orphaned parts are swept', async () => {
    const store = memoryStore();
    store.parts.set(`${TRIP}|gone|itinerary`, 'x');
    await sweep(store, NOW);
    expect(store.parts.size).toBe(0);
  });
});

describe('freshness', () => {
  it('a fact is only current until its expiry; no expiry means unknown', () => {
    expect(factIsCurrent({ value_status: 'known', expires_at: '2026-10-23T00:00:00Z' }, NOW)).toBe(true);
    expect(factIsCurrent({ value_status: 'known', expires_at: '2026-10-21T00:00:00Z' }, NOW)).toBe(false);
    expect(factIsCurrent({ value_status: 'known', expires_at: null }, NOW)).toBe(false);
  });

  it('the device copy is flagged after 24 hours without a refresh', () => {
    expect(copyAge({ activatedAt: '2026-10-22T07:00:00Z', lastCheckedAt: null }, NOW).stale).toBe(false);
    expect(copyAge({ activatedAt: '2026-10-20T07:00:00Z', lastCheckedAt: '2026-10-21T07:00:00Z' }, NOW).stale).toBe(true);
  });

  it('condition-type keys are recognised as volatile', () => {
    expect(['trail_status', 'road_access', 'opening_hours', 'guided_access_required'].every(isVolatileFact)).toBe(true);
    expect(isVolatileFact('artist')).toBe(false);
  });
});

describe('OfflineTripView', () => {
  it('shows every day, checks, places with check times, bookings, and no live claims', async () => {
    render(<OfflineTripView trip={await loaded()} now={NOW} />);
    expect(screen.getByText('Day 1 · 2026-10-21')).toBeTruthy();
    expect(screen.getByText('Day 2 · 2026-10-22')).toBeTruthy();
    expect(screen.getByText(/No live conditions/)).toBeTruthy();
    expect(screen.queryByText(/Nothing here is live/)).toBeNull();
    expect(screen.getAllByText(/Travel time between stops: Unknown/)).toHaveLength(2);
    expect(screen.getByText(/visitor info: Tours run daily · verified · as checked .* · recheck due/)).toBeTruthy();
    expect(screen.queryByText(/valid until/)).toBeNull();
    expect(screen.getByText(/road access: paved .*Not live: conditions may have changed/)).toBeTruthy();
    expect(screen.getByText(/trail status: Unknown \(source check expired/)).toBeTruthy();
    expect(screen.queryByText(/trail status: open/)).toBeNull();
    expect(screen.getByText(/no expiry: Unknown/)).toBeTruthy();
    expect(screen.getByText('Coordinates: not available (no verified source)')).toBeTruthy();
    expect(screen.getByText(/Confirmation \*\*\*\*1234/)).toBeTruthy();
    expect(screen.queryByText(/ABC123456/)).toBeNull(); // raw import text is not shown offline
    expect(screen.getByText(/WARNING \(acknowledged\): Cannot verify there is enough time → unknown/)).toBeTruthy();
    expect(screen.getByText(/INFO: Travel time unknown \(×2\)/)).toBeTruthy();
    expect(screen.getByText(/Recorded when this copy was saved/)).toBeTruthy();
  });

  it('never shows Travel-Ready from a device copy, and warns about stale plans and old copies', async () => {
    const store = memoryStore();
    const io = fakeIo();
    io.current = parts('a', TRIP, { status: 'travel_ready', stale: true });
    render(<OfflineTripView trip={await loaded(store, io)} now={new Date('2026-10-25T08:00:00Z')} />);
    expect(screen.queryByText('Travel-Ready')).toBeNull();
    expect(screen.getByText(/Fixed times changed after you approved this plan/)).toBeTruthy();
    expect(screen.getByText(/may be out of date/)).toBeTruthy();
  });

  it('conflicting sources read as unknown', async () => {
    const io = fakeIo();
    io.current = parts('a', TRIP, { conflicting: true });
    render(<OfflineTripView trip={await loaded(memoryStore(), io)} now={NOW} />);
    expect(screen.getByText('hours: Sources disagree; treat as unknown.')).toBeTruthy();
    expect(screen.queryByText(/hours: 9-5/)).toBeNull();
  });
});
