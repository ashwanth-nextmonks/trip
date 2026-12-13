/**
 * WP-OFFLINE-GAPS red proof for retention (black box, existing surfaces only): the age of a trip never deletes its
 * offline copy or key. Written before slice 7 and run against the unmodified code (see
 * docs/acceptance/offline-gaps/red-proof-retention.txt). Synthetic data only.
 */
import * as SecureStore from 'expo-secure-store';

import * as offline from '../offline';
import type { memoryStore } from '../offline/memoryStore';
import { downloadPackage, listCopies, loadOfflineTrip, sweep } from '../offline/package';
import { OTHER, TRIP, fakeIo } from '../test-utils/offline';

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
/** 2026-10-27 (the fixture's last day) + 400 days. */
const NOW = new Date('2027-12-01T12:00:00Z');
const ENDED_400_DAYS_AGO = '2026-10-27';
const ENDED_31_DAYS_AGO = '2027-10-31';

async function seed(tripId: string, endDate: string) {
  const io = fakeIo('a', tripId);
  io.current.manifest.trip_end_date = endDate; // not part of package_id (content-addressed by the part hashes)
  await downloadPackage(mem, io, tripId);
}
const keyStored = async (tripId: string) => (await SecureStore.getItemAsync(`offline-key-v2.${tripId}`)) !== null;

async function expectIntact() {
  expect((await listCopies(mem)).map((c) => [c.tripId, c.kind]).sort()).toEqual([[OTHER, 'readable'], [TRIP, 'readable']].sort());
  for (const id of [TRIP, OTHER]) {
    expect((await loadOfflineTrip(mem, id)).status).toBe('ok');
    expect(await keyStored(id)).toBe(true);
  }
}

beforeEach(async () => {
  await offline.removeAllOfflineData();
  await seed(TRIP, ENDED_400_DAYS_AGO);
  await seed(OTHER, ENDED_31_DAYS_AGO);
});
afterEach(async () => {
  await offline.removeAllOfflineData();
});

describe('red proof: trip age never deletes an offline copy', () => {
  it('sweep keeps copies whose trips ended 400 and 31 days ago, with their keys', async () => {
    await sweep(mem, NOW);
    await expectIntact();
  });

  it('startup housekeeping keeps copies whose trips ended 400 and 31 days ago, with their keys', async () => {
    await offline.startupHousekeeping(NOW);
    await expectIntact();
  });
});
