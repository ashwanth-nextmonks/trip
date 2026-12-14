/**
 * WP-OFFLINE-GAPS slice 7: a trip's age never deletes its offline copy or key. Old readable copies get one inline
 * storage suggestion (Keep / Remove / Decide later) on the trip list. Synthetic data only; Jest simulation.
 */
import { act, fireEvent, screen, waitFor } from '@testing-library/react-native';
import { router, Stack } from 'expo-router';
import { renderRouter } from 'expo-router/testing-library';
import * as SecureStore from 'expo-secure-store';
import { useState } from 'react';
import { AccessibilityInfo, Alert, Text } from 'react-native';

import { RetentionAdviceCard, resetRetentionAnnouncements } from '../components/RetentionAdviceCard';
import * as offline from '../offline';
import type { memoryStore } from '../offline/memoryStore';
import { downloadPackage, listCopies, loadOfflineTrip, sweep, type CopyView, type ReadableCopy } from '../offline/package';
import { remindAfter, retentionAdvice, tripEndedLongAgo } from '../offline/retention';
import type { RetentionChoice } from '../offline/types';
import { TripListScreen } from '../screens/TripListScreen';
import { INSTANCE, OTHER, TRIP, fakeIo, parts } from '../test-utils/offline';
import { downloadAs, testBinding } from '../test-utils/session';

jest.unmock('expo-router');

const mem = offline.offlineStore as ReturnType<typeof memoryStore>;
const DAY = 86_400_000;
const TITLE = 'vegas-pilot-2026';
const isoDay = (d: Date) => d.toISOString().slice(0, 10);
const keyStored = async (tripId: string) => (await SecureStore.getItemAsync(`offline-key-v2.${tripId}`)) !== null;

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

async function seed(tripId: string, endDate: string, variant = 'a', title = TITLE) {
  const io = fakeIo(variant, tripId);
  io.current.manifest.trip_end_date = endDate;
  io.current.manifest.title = title;
  await downloadPackage(mem, io, tripId);
}

beforeEach(async () => {
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string) => (new URL(String(url)).pathname === '/v1/trips' ? reply([]) : new Promise(() => {})));
  resetRetentionAnnouncements();
  jest.spyOn(AccessibilityInfo, 'announceForAccessibility').mockClear();
  await offline.removeAllOfflineData();
});
afterEach(async () => {
  jest.restoreAllMocks();
  await act(async () => offline.removeAllOfflineData());
});

describe('age never deletes a copy', () => {
  it('trips that ended 31 and 400 days ago stay intact with their keys after sweep and startup housekeeping', async () => {
    const now = new Date('2027-12-01T12:00:00Z');
    await seed(TRIP, isoDay(new Date(now.getTime() - 400 * DAY)));
    await seed(OTHER, isoDay(new Date(now.getTime() - 31 * DAY)));
    expect(await sweep(mem, now)).toEqual([]);
    await offline.startupHousekeeping(now);
    for (const id of [TRIP, OTHER]) {
      expect((await loadOfflineTrip(mem, id)).status).toBe('ok');
      expect(await keyStored(id)).toBe(true);
    }
  });

  it('a retention "Keep" does not stop a confirmed deletion from the copy’s own server', async () => {
    await seed(TRIP, '2025-01-01');
    const pkg = (await mem.listAll())[0].package_id;
    await offline.chooseRetention({ tripId: TRIP, packageId: pkg }, 'keep');
    expect(mem.retention.size).toBe(1);
    await offline.reconcileOfflineCopies([], async () => ({ kind: 'deleted', serverInstanceId: INSTANCE, deletedAt: '2026-10-20T00:00:00+00:00' }));
    expect(mem.rows.size).toBe(0);
    expect(mem.retention.size).toBe(0);
    expect(await keyStored(TRIP)).toBe(false);
  });
});

describe('retentionAdvice (pure)', () => {
  const NOW = new Date('2027-06-01T12:00:00Z');
  const view = (over: Partial<ReadableCopy> = {}): CopyView => ({
    kind: 'readable',
    tripId: TRIP,
    state: 'ok',
    packageId: 'pkg-1',
    title: TITLE,
    startDate: null,
    endDate: '2027-04-01',
    apiBaseUrl: null,
    ownerId: null,
    serverInstanceId: null,
    versionId: null,
    versionNumber: null,
    totalBytes: null,
    activatedAt: null,
    lastCheckedAt: null,
    ...over,
  });
  const ended = (days: number) => isoDay(new Date(NOW.getTime() - days * DAY));
  const choice = (c: RetentionChoice['choice'], decidedAt: Date, packageId = 'pkg-1'): RetentionChoice => ({
    trip_id: TRIP,
    package_id: packageId,
    choice: c,
    decided_at: decidedAt.toISOString(),
    remind_after: remindAfter(c, decidedAt),
  });

  it('is given only for trips that ended more than 30 days ago', () => {
    expect(retentionAdvice([view({ endDate: ended(30) })], [], NOW)).toEqual([]);
    expect(retentionAdvice([view({ endDate: ended(29) })], [], NOW)).toEqual([]);
    expect(retentionAdvice([view({ endDate: ended(32) })], [], NOW)).toEqual([{ tripId: TRIP, packageId: 'pkg-1', title: TITLE, endDate: ended(32) }]);
    expect(retentionAdvice([view({ endDate: ended(400) })], [], NOW)).toHaveLength(1);
    expect(tripEndedLongAgo('not-a-date', NOW)).toBe(false);
  });

  it('is never given for a locked copy (its dates are sealed) or a copy whose end date is unknown', () => {
    const locked: CopyView = { kind: 'locked', tripId: TRIP, packageId: 'pkg-1', sizeBytes: 10 };
    expect(retentionAdvice([locked, { ...locked, unknownOrigin: true }], [], NOW)).toEqual([]);
    expect(retentionAdvice([view({ state: 'damaged', endDate: null })], [], NOW)).toEqual([]);
  });

  it('Keep hides it for 180 days, Decide later for 30 days', () => {
    const v = [view({ endDate: ended(100) })];
    const at = (days: number) => new Date(NOW.getTime() + days * DAY);
    const keep = [choice('keep', NOW)];
    expect(retentionAdvice(v, keep, at(179))).toEqual([]);
    expect(retentionAdvice(v, keep, at(181))).toHaveLength(1);
    const later = [choice('later', NOW)];
    expect(retentionAdvice(v, later, at(29))).toEqual([]);
    expect(retentionAdvice(v, later, at(31))).toHaveLength(1);
  });

  it('a re-download (new package id) resets the reminder', () => {
    const v = [view({ endDate: ended(100), packageId: 'pkg-2' })];
    expect(retentionAdvice(v, [choice('keep', NOW, 'pkg-1')], NOW)).toHaveLength(1);
  });

  it('lists the oldest trip first', () => {
    const v = [view({ tripId: OTHER, endDate: ended(40) }), view({ endDate: ended(400) })];
    expect(retentionAdvice(v, [], NOW).map((a) => a.tripId)).toEqual([TRIP, OTHER]);
  });
});

describe('retention choices in the store', () => {
  it('a choice needs the active package it is about; a new package clears it, an unchanged one keeps it', async () => {
    await seed(TRIP, '2025-01-01', 'a');
    const pkgA = (await mem.listAll())[0].package_id;
    await offline.chooseRetention({ tripId: TRIP, packageId: 'some-other-package' }, 'keep');
    expect(mem.retention.size).toBe(0);
    await offline.chooseRetention({ tripId: TRIP, packageId: pkgA }, 'keep');
    expect([...mem.retention.values()]).toEqual([expect.objectContaining({ trip_id: TRIP, package_id: pkgA, choice: 'keep' })]);
    await downloadPackage(mem, fakeIo('a', TRIP), TRIP); // up to date: same package, choice stands
    expect(mem.retention.size).toBe(1);
    await downloadPackage(mem, fakeIo('b', TRIP), TRIP); // re-downloaded new content
    expect(mem.retention.size).toBe(0);
    expect(parts('b', TRIP).manifest.package_id).not.toBe(pkgA);
  });

  it('removing the copy or every copy removes the choice', async () => {
    await seed(TRIP, '2025-01-01');
    await seed(OTHER, '2025-01-01');
    for (const r of await mem.listAll()) await offline.chooseRetention({ tripId: r.trip_id, packageId: r.package_id }, 'later');
    await offline.removeTripOffline(TRIP);
    expect([...mem.retention.keys()]).toEqual([OTHER]);
    await offline.removeAllOfflineData();
    expect(mem.retention.size).toBe(0);
  });
});

describe('storage suggestion on the trip list', () => {
  const longAgo = () => isoDay(new Date(Date.now() - 60 * DAY));
  const recent = () => isoDay(new Date(Date.now() - 5 * DAY));
  const settle = async () => {
    for (let i = 0; i < 6; i++) await act(async () => {});
  };
  const renderList = () =>
    renderRouter({ _layout: () => <Stack />, index: TripListScreen, other: () => <Text>Other stub</Text> }, { initialUrl: '/' });
  const suggestionAnnouncements = () =>
    (AccessibilityInfo.announceForAccessibility as jest.Mock).mock.calls.map(([m]) => String(m)).filter((m) => m.startsWith('Storage suggestion'));
  const card = () => screen.queryByText('Storage suggestion');

  it('is shown inline for an old copy only, with accessible choices, announced once while focused', async () => {
    await seed(TRIP, longAgo());
    await seed(OTHER, recent(), 'a', 'Synthetic recent trip');
    renderList();
    await waitFor(() => expect(card()).toBeTruthy());
    await settle();
    for (const name of [`Keep the offline copy of ${TITLE}`, `Remove the offline copy of ${TITLE}`, `Decide later about the offline copy of ${TITLE}`]) {
      expect(screen.getByRole('button', { name })).toBeTruthy();
    }
    expect(screen.queryByRole('button', { name: 'Keep the offline copy of Synthetic recent trip' })).toBeNull();
    expect(suggestionAnnouncements()).toEqual([
      `Storage suggestion: the trip ${TITLE} ended more than 30 days ago. Its offline copy has not been removed.`,
    ]);
    expect(screen.UNSAFE_queryAllByProps({ accessibilityLiveRegion: 'polite' })).toHaveLength(0);
    // A reload (focus, pull) does not announce it again.
    await act(async () => router.push('/other'));
    await act(async () => router.back());
    await settle();
    expect(suggestionAnnouncements()).toHaveLength(1);
  });

  it('is never shown for a locked copy', async () => {
    await downloadAs(mem, fakeIo('a', TRIP, { server: { apiBaseUrl: testBinding().api_base_url, ownerId: 'owner-b' } }), TRIP);
    renderList();
    await waitFor(() => expect(screen.getByText('Locked offline copy')).toBeTruthy());
    await settle();
    expect(card()).toBeNull();
    expect(suggestionAnnouncements()).toEqual([]);
  });

  it('a suggestion that appears while another screen is in front is not announced, nor on return', async () => {
    await seed(TRIP, longAgo());
    const views = await listCopies(mem);
    let show!: (v: CopyView[]) => void;
    function Host() {
      const [copies, setCopies] = useState<CopyView[]>([]);
      show = setCopies;
      return <RetentionAdviceCard copies={copies} />;
    }
    renderRouter({ _layout: () => <Stack />, index: Host, other: () => <Text>Other stub</Text> }, { initialUrl: '/' });
    await settle();
    await act(async () => router.push('/other'));
    await settle();
    await act(async () => show(views)); // the suggestion is computed while /other is in front
    await settle();
    expect(suggestionAnnouncements()).toEqual([]);
    await act(async () => router.back());
    await settle();
    expect(card()).toBeTruthy();
    expect(suggestionAnnouncements()).toEqual([]);
  });

  it('Keep hides it and stores a 180-day reminder; the copy stays', async () => {
    await seed(TRIP, longAgo());
    renderList();
    const keep = await screen.findByRole('button', { name: `Keep the offline copy of ${TITLE}` });
    const before = Date.now();
    await act(async () => fireEvent.press(keep));
    await waitFor(() => expect(card()).toBeNull());
    const [c] = [...mem.retention.values()];
    expect(c.choice).toBe('keep');
    const days = (Date.parse(c.remind_after) - before) / DAY;
    expect(days).toBeGreaterThan(179.9);
    expect(days).toBeLessThan(180.1);
    expect((await loadOfflineTrip(mem, TRIP)).status).toBe('ok');
  });

  it('Decide later hides it and stores a 30-day reminder; nothing is removed', async () => {
    await seed(TRIP, longAgo());
    renderList();
    const later = await screen.findByRole('button', { name: `Decide later about the offline copy of ${TITLE}` });
    const before = Date.now();
    await act(async () => fireEvent.press(later));
    await waitFor(() => expect(card()).toBeNull());
    const [c] = [...mem.retention.values()];
    expect(c.choice).toBe('later');
    const days = (Date.parse(c.remind_after) - before) / DAY;
    expect(days).toBeGreaterThan(29.9);
    expect(days).toBeLessThan(30.1);
    expect(mem.rows.size).toBe(1);
  });

  it('Remove asks first (saying the server trip stays), then destroys the copy and key and calls no server DELETE', async () => {
    await seed(TRIP, longAgo());
    const alert = jest.spyOn(Alert, 'alert').mockImplementation(() => undefined);
    renderList();
    fireEvent.press(await screen.findByRole('button', { name: `Remove the offline copy of ${TITLE}` }));
    expect(mem.rows.size).toBe(1); // nothing before confirming
    const [title, message, buttons] = alert.mock.calls[0];
    expect(title).toBe(`Remove ${TITLE} from this device?`);
    expect(message).toMatch(/Your trip on the server is not deleted or changed/);
    await act(async () => buttons!.find((b) => b.text === 'Remove from this device')!.onPress!());
    await settle();
    expect(mem.rows.size).toBe(0);
    expect(mem.parts.size).toBe(0);
    expect(await keyStored(TRIP)).toBe(false);
    expect(mockFetch.mock.calls.filter(([, init]) => (init as { method?: string } | undefined)?.method === 'DELETE')).toEqual([]);
    expect(card()).toBeNull();
  });
});
