// Crafted deep links and malformed URI input. Uses the real expo-router (unmocked below) and the real
// query-string -> decode-uri-component chain that ships in the bundle.
import { act, screen } from '@testing-library/react-native';
import { renderRouter } from 'expo-router/testing-library';

import ConsentRoute from '../../app/trip/[tripId]/consent';
import DraftRoute from '../../app/trip/[tripId]/draft/[versionId]';
import HistoryRoute from '../../app/trip/[tripId]/history';
import TripRoute from '../../app/trip/[tripId]/index';
import SourceRoute from '../../app/trip/[tripId]/source';
import TravelersRoute from '../../app/trip/[tripId]/travelers';
import { redirectSystemPath } from '../../app/+native-intent';
import { MAX_LINK_LENGTH, routeId, safeSystemPath } from '../lib/routeParams';

jest.unmock('expo-router');

/* eslint-disable @typescript-eslint/no-require-imports */
const path = require('path');
const queryString: { parse: (q: string) => Record<string, unknown> } = require('query-string');
// Resolve the copy query-string itself loads, not the top-level direct dependency.
const fromQueryString = { paths: [path.dirname(require.resolve('query-string'))] };
const decode: (s: string) => string = require(require.resolve('decode-uri-component', fromQueryString));
const decoderPkg: { version: string } = require(require.resolve('decode-uri-component/package.json', fromQueryString));
/* eslint-enable @typescript-eslint/no-require-imports */

const TRIP = '3f2b8c1e-9a4d-4e2f-8b6a-1c2d3e4f5a6b';
const VERSION = '0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d';
// GHSA-vcc3-ghjq-m6fr trigger: one long run of undecodable percent bytes. decode-uri-component 0.2.2 needs
// ~0.45 s for 100 and ~30 s for 400 repetitions (measured 2026-10-21); 0.5.0 handles 150 in ~1 ms. The count
// is kept small so a regression to 0.2.x fails the time bound instead of hanging the test run.
const HOSTILE = '%C2'.repeat(150);
// 0.5.0 is still super-linear on many *distinct* malformed runs; links are capped at MAX_LINK_LENGTH for that.
const distinctRuns = (n: number) =>
  Array.from({ length: n }, (_, i) => `%C2%${(i >> 8).toString(16).padStart(2, '0')}%${(i & 255).toString(16).padStart(2, '0')}x`).join('');

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
beforeEach(() => {
  mockFetch.mockReset();
  mockFetch.mockReturnValue(new Promise(() => {})); // screens stay loading; we only inspect requests
});

describe('decode-uri-component override', () => {
  it('resolves to the patched build, not the vulnerable 0.2.x', () => {
    expect(decoderPkg.version).toBe('0.5.0-cjs.1');
    expect(typeof decode).toBe('function'); // query-string 7 calls require(...) directly
  });

  it('decodes the advisory trigger quickly through query-string', () => {
    const started = Date.now();
    const parsed = queryString.parse(`?a=${HOSTILE}&b=${'%E0%A4%A'.repeat(150)}&c=${'%FF%FE'.repeat(150)}`);
    expect(Date.now() - started).toBeLessThan(250);
    expect(typeof parsed.a).toBe('string');
  });

  it('decodes a maximum-length link of distinct malformed runs quickly', () => {
    const query = `?a=${distinctRuns(1000)}`.slice(0, MAX_LINK_LENGTH);
    const started = Date.now();
    queryString.parse(query);
    expect(Date.now() - started).toBeLessThan(250);
  });

  it.each([
    ['st%C3%A5le', 'ståle'],
    ['%', '%'],
    ['%%', '%%'],
    ['%G1', '%G1'],
    ['%E0%A4%A', '%E0%A4%A'],
    ['%C2', '�'],
    ['%FF%FE', '��'],
    ['a%20b%ZZ%C3%A5', 'a b%ZZå'],
    ['%F0%9F%8C%B5', '🌵'],
  ])('decodes %j without throwing', (input, expected) => {
    expect(decode(input)).toBe(expected);
  });

  it('rejects non-string input like upstream', () => {
    expect(() => decode(undefined as unknown as string)).toThrow(TypeError);
  });
});

describe('oversized system links', () => {
  it('are redirected to the trip list before expo-router parses them', () => {
    const long = `/trip/${TRIP}?a=${distinctRuns(20000)}`;
    expect(long.length).toBeGreaterThan(MAX_LINK_LENGTH);
    expect(redirectSystemPath({ path: long, initial: true })).toBe('/');
    expect(safeSystemPath(`/trip/${TRIP}/draft/${VERSION}`)).toBe(`/trip/${TRIP}/draft/${VERSION}`);
    expect(redirectSystemPath({ path: 'x'.repeat(MAX_LINK_LENGTH), initial: false })).toHaveLength(MAX_LINK_LENGTH);
  });

  it('never throws on non-string input', () => {
    expect(redirectSystemPath({ path: undefined as unknown as string, initial: true })).toBe('/');
  });
});

describe('routeId', () => {
  it('accepts server-issued ids only', () => {
    expect(routeId(TRIP)).toBe(TRIP);
  });

  it.each([
    [undefined],
    [''],
    [[TRIP, TRIP]],
    ['..'],
    ['../me/dashboard'],
    [`${TRIP}/reservations/x`],
    [`${TRIP}?x=1`],
    [`${TRIP}#x`],
    [`${TRIP}\u0000`],
    [`${TRIP} `],
    [`${TRIP}%2F..`],
    ['pilot'],
    [HOSTILE],
    [TRIP.toUpperCase()], // the server issues lowercase ids only
  ])('rejects %j', (value) => {
    expect(routeId(value as string | string[] | undefined)).toBeNull();
  });
});

const routes = {
  'trip/[tripId]/index': TripRoute,
  'trip/[tripId]/consent': ConsentRoute,
  'trip/[tripId]/history': HistoryRoute,
  'trip/[tripId]/source': SourceRoute,
  'trip/[tripId]/travelers': TravelersRoute,
  'trip/[tripId]/draft/[versionId]': DraftRoute,
};

async function open(url: string) {
  renderRouter(routes, { initialUrl: url });
  await act(async () => {});
}

const requestedPaths = () => mockFetch.mock.calls.map(([url]) => new URL(String(url)).pathname);

describe('crafted deep links', () => {
  it.each([
    '/trip/..%2F..%2Fme%2Fdashboard',
    '/trip/x%2Freservations%2Fy',
    '/trip/not-a-trip',
    `/trip/${TRIP}%00`,
    `/trip/${HOSTILE}`,
    '/trip/..%2Fx/consent',
    '/trip/..%2Fx/history',
    '/trip/..%2Fx/source',
    '/trip/..%2Fx/travelers',
    `/trip/${TRIP}/draft/..%2F..%2Fpublish`,
    `/trip/..%2Fx/draft/${VERSION}`,
  ])('%s shows the invalid-link screen and sends no request', async (url) => {
    await open(url);
    expect(screen.getByText('Link not recognised')).toBeTruthy();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('encoded dot segments are normalised by the router and never reach a trip screen', async () => {
    await open('/trip/%2E%2E');
    expect(screen.queryByText('Link not recognised')).toBeNull(); // no trip screen mounted at all
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('a hostile query string does not stall routing', async () => {
    const warn = jest.spyOn(console, 'warn').mockImplementation(() => {});
    const started = Date.now();
    await open(`/trip/${TRIP}?x=${HOSTILE}&tripId=..%2F..%2Fme`);
    expect(Date.now() - started).toBeLessThan(1000);
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("param 'tripId' was specified both in the path"));
    warn.mockRestore();
    expect(screen.queryByText('Link not recognised')).toBeNull();
    // The path segment wins over a same-named query param; the request targets the real trip only.
    expect(requestedPaths()).toEqual([`/v1/trips/${TRIP}`]);
  });

  it('a valid link loads only that trip', async () => {
    await open(`/trip/${TRIP}`);
    expect(screen.queryByText('Link not recognised')).toBeNull();
    expect(requestedPaths()).toEqual([`/v1/trips/${TRIP}`]);
  });

  it('a valid draft link passes both ids through', async () => {
    await open(`/trip/${TRIP}/draft/${VERSION}`);
    expect(screen.queryByText('Link not recognised')).toBeNull();
    // Every id-bearing request targets the linked trip; the only other request is the fixed, id-free AI status.
    const paths = requestedPaths();
    expect(paths.filter((p) => p !== '/v1/meta/ai').every((p) => p.startsWith(`/v1/trips/${TRIP}`))).toBe(true);
    expect(paths.filter((p) => p === '/v1/meta/ai')).toHaveLength(1);
    expect(paths).toContain(`/v1/trips/${TRIP}/versions/${VERSION}`);
  });
});
