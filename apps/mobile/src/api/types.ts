// Response shapes mirrored by hand from services/api (see packages/contracts/README.md).

export type VersionStatus =
  | 'imported'
  | 'draft'
  | 'published_unverified'
  | 'travel_ready'
  | 'rejected'
  | 'superseded';

export type Stop = {
  stop_key: string;
  place_name: string;
  // CR-005: canonical place link; null/absent = unresolved (the typed name is kept as-is).
  place_id?: string | null;
  place_status: 'unverified' | 'verified';
  planned_local_time: string | null;
  time_qualifier: 'exact' | 'approx' | 'unknown';
  planned_tz: string | null;
  tz_status: 'user_confirmed' | 'unknown';
  duration_min: number | null;
  time_provenance: 'none' | 'user_provided';
  note: string | null;
  added_by: string;
};

export type Day = {
  date: string;
  day_index: number;
  source_weekday_label: string | null;
  overnight: { label: string | null; status: 'user_declared' | 'unspecified' };
  note: string | null;
  stops: Stop[];
  booking_ids: string[];
};

export type Itinerary = { start_date: string; end_date: string; days: Day[] };

export type Booking = {
  id: string;
  day_date: string;
  kind: string;
  label: string;
  raw_text: string;
  planned_local_time: string | null;
  time_qualifier: 'exact' | 'approx' | 'unknown';
  planned_tz: string | null;
  tz_status: 'user_confirmed' | 'unknown';
  status: 'user_declared' | 'verified' | 'unknown';
  is_hard: boolean;
  revision: number;
};

export type Trip = {
  id: string;
  title: string;
  start_date: string;
  end_date: string;
  published_version_id: string | null;
  imported_version_id: string | null;
  open_draft_ids: string[];
  bookings?: Booking[];
};

export type VersionSummary = {
  id: string;
  version_number: number;
  status: VersionStatus;
  revision: number;
  origin: string;
  parent_version_id: string | null;
  content_sha256: string;
  created_at: string;
  published_at: string | null;
};

export type Version = VersionSummary & {
  content: Itinerary;
  // Present on published versions: the exact fixed times the user approved.
  approval?: { bookings_snapshot?: Booking[] } | null;
};

export type Issue = {
  code: string;
  severity: 'critical' | 'high' | 'warning' | 'info';
  blocking: boolean;
  ackable: boolean;
  resolves_on_ack: boolean;
  blocks_travel_ready: boolean;
  subject: string;
  message: string;
  fingerprint: string;
  acknowledged: boolean;
};

export type Validation = {
  version_id: string;
  revision: number;
  content_sha256: string;
  issues: Issue[];
  publishable: boolean;
  publish_blockers: string[];
  travel_ready: boolean;
  travel_ready_blocker_count: number;
};

export type Diff = { lines: string[]; changes: Record<string, unknown>[] };

export type Proposal = {
  id: string;
  proposer: string;
  model_id: string;
  input_text: string;
  ops: Record<string, unknown>[];
  parse_status: string;
  messages: string[];
  status: 'pending' | 'applied' | 'rejected' | 'invalid' | 'no_changes';
  preview: { diff: Diff | null; validation: Validation | null; error: { code: string; message: string } | null };
};

export type Traveler = {
  id: string;
  label: string;
  age_years: number | null;
  is_pet: boolean;
  pet_species: string | null;
  mobility_needs: string[];
  allergies: string[];
  diet: string[];
  pace: 'relaxed' | 'moderate' | 'packed' | 'unknown';
  revision: number;
};

// GET /v1/meta/consent-texts. Consent is to a named AI provider. When the server runs no AI provider, `provider` is
// null and every scope has text/sha256 null and available false: there is nothing to consent to.
export type ConsentScope = { text: string | null; sha256: string | null; available: boolean };

export type ConsentTexts = {
  policy_version: string;
  provider: { id: string; display_name: string } | null;
  available: boolean;
  message: string | null;
  scopes: Record<string, ConsentScope>;
};

// GET /v1/trips/{id}/consents/grants. Every active (unrevoked) AI permission this user gave for the trip, under any
// provider. `current` is false for grants that no longer count (another provider, older text, AI off); they are
// never used but stay until withdrawn.
export type ConsentGrant = {
  scope: string;
  provider_id: string | null;
  policy_version: string;
  granted_at: string;
  current: boolean;
};

// GET /v1/meta/ai. Public server-wide AI availability; per-user rate limits are reported only as 429 responses.
export type AiStatus = {
  status: 'available' | 'disabled' | 'budget_exhausted';
  provider_id: string | null;
  display_name: string | null;
  message?: string | null;
};

export type RawImport = {
  id: string;
  source_label: string;
  payload_sha256: string;
  imported_at: string;
  intact: boolean;
  payload_text: string;
};

export type PlaceSource = {
  url: string | null;
  title: string | null;
  publisher: string | null;
  retrieved_at: string;
  content_sha256: string | null;
  supports: string[];
  attribution: string | null;
  redistribution_allowed: boolean;
};

export type PlaceSuggestion = {
  place_id: string;
  canonical_name: string;
  place_type: string;
  record_status: string;
  score: number;
  reasons: string[];
  confidence: 'high' | 'medium' | 'low';
  confidence_basis: 'name_match_only';
  verification_status: string;
  within: { place_id: string; name: string; type: string; verified: boolean }[];
  accommodation: {
    brand: string | null;
    street: string | null;
    locality: string | null;
    region_code: string | null;
    verification_status: string;
  } | null;
  sources: PlaceSource[];
  requires_confirmation: true;
};

export type PlaceSearchResult = {
  query: string;
  outcome: 'exact' | 'ambiguous' | 'weak' | 'none';
  reason: string;
  auto_link: false;
  selected_place_id: null;
  selection_required: boolean;
  disambiguation: { required: boolean; reasons: string[]; check: string[] };
  suggestions: PlaceSuggestion[];
};
