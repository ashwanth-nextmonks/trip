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
  /**
   * Random id of the server database that produced the package (not part of package_id). Optional: servers before
   * migration 0006 do not send it, and a copy kept on the "up to date" path keeps its older sealed manifest.
   */
  server_instance_id?: string | null;
};

/**
 * Which server a copy was downloaded from: API base URL, owner (today the development user id) and the server
 * database's instance id. Any NULL means "unknown", and an unknown identity can never confirm a deletion.
 */
export type CopyIdentity = {
  api_base_url: string | null;
  owner_id: string | null;
  server_instance_id: string | null;
};

/** A fully known identity (the verified binding's). */
export type KnownIdentity = { api_base_url: string; owner_id: string; server_instance_id: string };

/**
 * One row per package. At most one `active` package per trip; `staging` holds an in-progress download. Only ids,
 * state, the trip end date (for the storage recommendation; age never deletes a copy), timestamps and the server identity are stored in clear; the
 * manifest, including the trip title, is sealed like the parts. Identity columns are NULL for rows written before
 * they existed and for staged (not yet activated) packages.
 */
export type PackageRow = {
  trip_id: string;
  package_id: string;
  state: 'staging' | 'active';
  manifest_sealed: string;
  trip_end_date: string;
  activated_at: string | null;
  last_checked_at: string | null;
} & CopyIdentity;

/**
 * The user chose "Keep on this device" for a copy whose trip the server could not confirm, while connected to
 * `server_key` (API base URL + owner). `server_instance_id` is the instance observed when they decided (nullable).
 * Stored next to the copies, so removing a copy or every copy removes its decisions too.
 */
export type KeepDecision = {
  trip_id: string;
  server_key: string;
  server_instance_id: string | null;
  decided_at: string;
};

/**
 * The user's answer to the storage recommendation for an old copy (offline/retention.ts). Bound to the package it
 * was given for: a re-download (new package_id) makes it void. `remind_after` is when the recommendation may be
 * shown again. Stored next to the copies; removed with the copy and with every copy. No trip content.
 */
export type RetentionChoice = {
  trip_id: string;
  package_id: string;
  choice: 'keep' | 'later';
  decided_at: string;
  remind_after: string;
};

/**
 * Storage contract. Implementations must make `activate` atomic (the new package becomes the only active one for
 * the trip, old active and its parts removed, or nothing changes), must refuse a part for a package that is not
 * staged, and must not leave parts without their package row.
 */
export interface PackageStore {
  getPackages(tripId: string): Promise<PackageRow[]>;
  listAll(): Promise<PackageRow[]>;
  /**
   * The identity (when given) is recorded on the staged row too, so an unfinished download is bound to the account
   * that started it; rows staged without one (older app versions) stay NULL = unknown = locked.
   */
  putStaging(row: Omit<PackageRow, 'state' | 'activated_at' | 'last_checked_at' | keyof CopyIdentity> & Partial<CopyIdentity>): Promise<void>;
  /** Stored bytes of a trip's packages and parts (sealed sizes), computed without decrypting anything. */
  sizeBytes(tripId: string): Promise<number>;
  /** Stored part payloads are opaque (encrypted) strings. */
  getPart(tripId: string, packageId: string, name: PartName): Promise<string | null>;
  /** Returns false (and stores nothing) when the package is not staged, e.g. removed mid-download. */
  putPart(tripId: string, packageId: string, name: PartName, payload: string): Promise<boolean>;
  /** Active row and its parts read together, so a concurrent activation cannot produce a mixed view. */
  readActive(tripId: string): Promise<{ row: PackageRow; parts: Partial<Record<PartName, string>> } | null>;
  deletePackage(tripId: string, packageId: string): Promise<void>;
  /** Promotes the staged package and records the server identity it was downloaded from. */
  activate(tripId: string, packageId: string, activatedAt: string, identity: CopyIdentity): Promise<void>;
  touch(tripId: string, packageId: string, checkedAt: string): Promise<void>;
  /**
   * Records the server instance id on a package whose stored id is NULL, only when its stored API base URL and owner
   * equal the given ones. No-op otherwise (never overwrites a known id, never fills in an unknown URL or owner).
   */
  backfillInstance(tripId: string, packageId: string, instanceId: string, apiBaseUrl: string, ownerId: string): Promise<void>;
  /**
   * Legacy recovery (offline/package.ts `recoverLegacyPackage`): in ONE atomic step, fills only the NULL identity
   * fields of the ACTIVE row (tripId, packageId) with `identity`, and only when every non-null field already equals
   * `identity` and at least one field is NULL. A known field is never overwritten. Returns whether the row changed.
   */
  bindLegacyIdentity(tripId: string, packageId: string, identity: KnownIdentity): Promise<boolean>;
  /** Removes the trip's packages, parts, keep decisions and retention choice. */
  deleteTrip(tripId: string): Promise<void>;
  /** Removes parts whose package row no longer exists. Returns how many were removed. */
  deleteOrphans(): Promise<number>;
  /** Removes every package, part, keep decision and retention choice. */
  deleteAll(): Promise<void>;
  getRetentionChoices(): Promise<RetentionChoice[]>;
  /**
   * Stores (or replaces) the trip's retention choice, only while the trip's ACTIVE package is `choice.package_id`
   * (a choice never outlives, or is attached to another version of, the copy it is about).
   */
  putRetentionChoice(choice: RetentionChoice): Promise<void>;
  deleteRetentionChoice(tripId: string): Promise<void>;
  getDecisions(): Promise<KeepDecision[]>;
  /** Stores (or replaces) a decision, only while the trip still has a copy on the device. */
  putDecision(decision: KeepDecision): Promise<void>;
  /** Without `serverKey`, removes every decision for the trip. */
  deleteDecision(tripId: string, serverKey?: string): Promise<void>;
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
