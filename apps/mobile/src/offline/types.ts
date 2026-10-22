// Offline trip package, format trip-offline-package/1 (see services/api/app/offline_package.py).

export const PACKAGE_FORMAT = 'trip-offline-package/1';
export const PART_NAMES = ['itinerary', 'places', 'bookings'] as const;
export type PartName = (typeof PART_NAMES)[number];

export type PartEntry = { name: PartName; sha256: string; bytes: number; media_type: string; private: boolean };

export type Manifest = {
  format: typeof PACKAGE_FORMAT;
  package_id: string;
  trip_id: string;
  title: string;
  trip_start_date: string;
  trip_end_date: string;
  version_id: string;
  version_number: number;
  version_status: string;
  generated_at: string;
  parts: PartEntry[];
  total_bytes: number;
  contains_live_conditions: false;
  maps: { status: string; reason: string };
  audio: { status: string; reason: string };
};

/**
 * One row per package. At most one `active` package per trip; `staging` holds an in-progress download. Only ids,
 * state, the trip end date (for the retention sweep) and timestamps are stored in clear; the manifest, including
 * the trip title, is sealed like the parts.
 */
export type PackageRow = {
  trip_id: string;
  package_id: string;
  state: 'staging' | 'active';
  manifest_sealed: string;
  trip_end_date: string;
  activated_at: string | null;
  last_checked_at: string | null;
};

/**
 * Storage contract. Implementations must make `activate` atomic (the new package becomes the only active one for
 * the trip, old active and its parts removed, or nothing changes), must refuse a part for a package that is not
 * staged, and must not leave parts without their package row.
 */
export interface PackageStore {
  getPackages(tripId: string): Promise<PackageRow[]>;
  listAll(): Promise<PackageRow[]>;
  putStaging(row: Omit<PackageRow, 'state' | 'activated_at' | 'last_checked_at'>): Promise<void>;
  /** Stored part payloads are opaque (encrypted) strings. */
  getPart(tripId: string, packageId: string, name: PartName): Promise<string | null>;
  /** Returns false (and stores nothing) when the package is not staged, e.g. removed mid-download. */
  putPart(tripId: string, packageId: string, name: PartName, payload: string): Promise<boolean>;
  /** Active row and its parts read together, so a concurrent activation cannot produce a mixed view. */
  readActive(tripId: string): Promise<{ row: PackageRow; parts: Partial<Record<PartName, string>> } | null>;
  deletePackage(tripId: string, packageId: string): Promise<void>;
  activate(tripId: string, packageId: string, activatedAt: string): Promise<void>;
  touch(tripId: string, packageId: string, checkedAt: string): Promise<void>;
  deleteTrip(tripId: string): Promise<void>;
  /** Removes parts whose package row no longer exists. Returns how many were removed. */
  deleteOrphans(): Promise<number>;
  deleteAll(): Promise<void>;
}

export type ItineraryPart = {
  trip: { id: string; title: string; start_date: string; end_date: string };
  version: { id: string; number: number; status: string; approved: boolean; content_sha256: string; published_at: string | null };
  itinerary: { start_date: string; end_date: string; days: OfflineDay[] };
  validation: { issues: OfflineIssue[]; publish_blocker_count: number; travel_ready: boolean };
  published_version_stale: boolean;
  travel_times: 'unknown';
  live_conditions: 'not_included';
};

export type OfflineStop = {
  stop_key: string;
  place_name: string;
  place_id: string | null;
  place_status: string;
  planned_local_time: string | null;
  time_qualifier: string;
  planned_tz: string | null;
  tz_status: string;
  duration_min: number | null;
  note: string | null;
};

export type OfflineDay = {
  date: string;
  day_index: number;
  source_weekday_label: string | null;
  overnight: { label: string | null; status: string };
  note: string | null;
  stops: OfflineStop[];
  booking_ids: string[];
};

export type OfflineIssue = {
  code: string;
  severity: string;
  blocking: boolean;
  message: string;
  fingerprint: string;
  acknowledged: boolean;
};

export type OfflineFact = {
  id: string;
  key: string;
  value: unknown;
  value_status: string;
  claim_status: string;
  freshness: string;
  checked_at: string;
  expires_at: string | null;
  evidence: string | null;
  source: { url: string | null; title: string | null; publisher: string | null; retrieved_at: string } | null;
};

export type OfflinePlace = {
  id: string;
  name: string;
  type: string;
  verification_status: string;
  coordinates: { lat: number; lon: number } | null;
  facts: Record<string, { status: string; facts: OfflineFact[] }>;
};

export type PlacesPart = {
  places: OfflinePlace[];
  unlinked_stops: { day_index: number; place_name: string }[];
  fact_policy: string;
};

export type FixedTime = {
  id: string;
  day_date: string;
  kind: string;
  label: string;
  planned_local_time: string | null;
  time_qualifier: string;
  planned_tz: string | null;
  tz_status: string;
  status: string;
};

export type Reservation = {
  id: string;
  kind: string;
  property_name: string;
  locality: string | null;
  region_code: string | null;
  check_in_date: string | null;
  check_out_date: string | null;
  confirmation_masked: string | null;
  status: string;
  linked_place_name: string | null;
};

export type BookingsPart = {
  fixed_times: FixedTime[];
  fixed_times_source: 'approval_snapshot' | 'current';
  reservations: Reservation[];
  verification: string;
};

export type OfflineTrip = {
  manifest: Manifest;
  itinerary: ItineraryPart;
  places: PlacesPart;
  bookings: BookingsPart;
  activatedAt: string;
  lastCheckedAt: string | null;
};
