import { fireEvent, render, screen, waitFor } from '@testing-library/react-native';

import type { PlaceSearchResult, PlaceSuggestion } from '../api/types';
import { PlaceSearchScreen } from '../screens/PlaceSearchScreen';

const mockFetch = jest.fn();
global.fetch = mockFetch as unknown as typeof fetch;
const reply = (body: unknown) => Promise.resolve({ ok: true, status: 200, json: async () => body });

const hotel = (id: string, area: string, verified: boolean): PlaceSuggestion => ({
  place_id: id,
  canonical_name: 'Rodeway Inn',
  place_type: 'lodging',
  record_status: 'candidate',
  score: 0.95,
  reasons: ['exact name or alias'],
  confidence: 'high',
  confidence_basis: 'name_match_only',
  verification_status: 'unverified',
  within: [{ place_id: `${id}-a`, name: area, type: 'city', verified }],
  accommodation: { brand: null, street: null, locality: null, region_code: null, verification_status: 'unverified' },
  sources: [
    { url: 'https://example.org/p', title: 'Listing', publisher: null, retrieved_at: '2026-10-12T22:00:00+00:00', content_sha256: null, supports: ['location'], attribution: null, redistribution_allowed: false },
  ],
  requires_confirmation: true,
});

const ambiguous: PlaceSearchResult = {
  query: 'Rodeway Inn',
  outcome: 'ambiguous',
  reason: 'Several places match equally well: Rodeway Inn, Rodeway Inn.',
  auto_link: false,
  selected_place_id: null,
  selection_required: true,
  disambiguation: { required: true, reasons: ['Several places match equally well: Rodeway Inn, Rodeway Inn.'], check: ['locality', 'street'] },
  suggestions: [hotel('p1', 'Page', false), hotel('p2', 'St. George', true)],
};

beforeEach(() => mockFetch.mockReset());

async function searchFor(text: string) {
  render(<PlaceSearchScreen />);
  fireEvent.changeText(screen.getByLabelText('Place name to search'), text);
  fireEvent.press(screen.getByLabelText('Search'));
  await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(1));
}

describe('PlaceSearchScreen', () => {
  it('shows ambiguous hotels side by side with what to check, and selects nothing', async () => {
    mockFetch.mockReturnValueOnce(reply(ambiguous));
    await searchFor('Rodeway Inn');
    expect(await screen.findByText(/Check: locality, street\./)).toBeTruthy();
    expect(screen.getAllByText('Rodeway Inn')).toHaveLength(2);
    expect(screen.getByText('In: Page (unverified)')).toBeTruthy();
    expect(screen.getByText('In: St. George')).toBeTruthy();
    expect(screen.getAllByText('Address: unknown')).toHaveLength(2);
    expect(screen.getAllByText(/Source: Listing \(checked 2026-10-12; supports location\)/)).toHaveLength(2);
    expect(screen.getAllByLabelText('Status: Unconfirmed catalog entry')).toHaveLength(2);
    expect(screen.queryByText(/selected/i)).toBeNull();
    expect(screen.queryByText(/%/)).toBeNull(); // no probability-like percentages
    expect(screen.getAllByLabelText('Status: Name match: exact')).toHaveLength(2);
    expect(screen.getByText(/2 possible matches/)).toBeTruthy();
  });

  it('says it does not guess when nothing matches', async () => {
    mockFetch.mockReturnValueOnce(reply({ ...ambiguous, outcome: 'none', selection_required: false, suggestions: [], disambiguation: { required: false, reasons: [], check: [] } }));
    await searchFor('Grand Canyon');
    expect(await screen.findByText(/does not guess places/)).toBeTruthy();
  });

  it('encodes the query and asks for labelled candidates', async () => {
    mockFetch.mockReturnValueOnce(reply({ ...ambiguous, suggestions: [] }));
    await searchFor('St. George & "Zion"/..');
    const url = String(mockFetch.mock.calls[0][0]);
    expect(url).toContain('/v1/places/search?include_candidates=true&q=St.%20George%20%26%20%22Zion%22%2F..');
  });

  it('does not search on empty input', () => {
    render(<PlaceSearchScreen />);
    fireEvent.press(screen.getByLabelText('Search'));
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it('marks an unverified address as unverified', async () => {
    const withAddress = hotel('p3', 'Page', false);
    withAddress.accommodation = { brand: null, street: '1 Main St', locality: 'Page', region_code: 'AZ', verification_status: 'unverified' };
    mockFetch.mockReturnValueOnce(reply({ ...ambiguous, outcome: 'exact', suggestions: [withAddress] }));
    await searchFor('Rodeway Inn');
    expect(await screen.findByText(/Address: 1 Main St, Page, AZ \(unverified\)/)).toBeTruthy();
  });
});
