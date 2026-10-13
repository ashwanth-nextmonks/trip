# Product requirements — Vegas pilot

## Mission
A destination-independent AI trip companion that imports real trips, validates feasibility, adapts schedules, and narrates verified nearby points of interest. Las Vegas, Valley of Fire, Zion, Arizona Hot Springs, Bryce, Kanab and Page are the initial pilot corridor.

## Required screens
Welcome/auth; trip import/setup; traveler profiles (ages, pets, mobility, allergies, diet, pace); trip preferences; generation/validation; itinerary overview; day detail/map; live trip; POI guide; AI chat; replan diff/approval; offline downloads; source/status details.

## Feature acceptance
1. Import screenshots or structured trip data and preserve raw source and provenance.
2. Detect date/weekday inconsistency, timezone shifts, overlap, unverified routing and missing arrival/check-in buffers.
3. Support hard constraints (flight, booked tour, lodging) and soft constraints (viewpoints, meals). Never auto-move hard constraints.
4. Render verified POI metadata: coordinates, category, expected duration, trail difficulty, pets, accessibility, restrooms, parking, permits, safety, opening status, citation, checked_at, expiry. Unknown fields are visibly unknown.
5. Provide location-aware opt-in audio with deduplication and no repeated triggers while driving.
6. Replanning returns a before/after diff and requires approval.
7. Offline itinerary and cached verified content work without network; map/audio packs depend on license and device support.
8. AI answers must ground factual claims in source records; if none, disclose uncertainty.
9. Protect privacy: least privilege, delete/export, retention policy, secrets server-side, location permission controls.
10. Provide automated unit, API, integration, UI and simulated GPS tests plus manual device test plan.

## Provider boundaries
Routing provider computes travel times. Weather provider supplies forecasts. Park/state/tribal/tour operators supply rules and booking details. AI only synthesizes source-backed content. No provider data -> no precise claim.

## MVP milestones
M0: Repo, CI, schemas, fixture, deterministic validator and unit tests.
M1 (re-scoped 2026-10-12, approved by product owner): conversational itinerary planning — trip import, traveler profiles, explicit AI permission, itinerary proposals (rule-based and AI), manual edits, natural-language change requests, version history with human-readable diffs, deterministic schedule/safety validation, and explicit approval. Validation, versioning, diff previews and user approval moved here from M2.
M2: Licensed routing provider, buffer computation, booking-change workflow (manual, re-confirmed), replanning against live constraints, timezone/flight/booking regression tests.
M3: GPS/geofences, audio, chat grounded retrieval, offline cache, CR-003 integrations.
M4: Real-device field testing and issue triage.

## Itinerary version statuses (M1)
- **Draft** — editable working copy. Never shown as the plan of record.
- **Published – Unverified** — the user explicitly approved it and no blocking issue remains, but at least one fact (travel time, conditions, reservation, place identity) has no verified, unexpired source. Shown with that label everywhere.
- **Travel-Ready** — approved and every readiness check passed with verified, unexpired sources. Unreachable in M1 by design because no live-intelligence source is connected.
- Also: *Original import* (immutable baseline), *Rejected*, *Superseded*.
Deterministic validators — not a model — decide whether a draft may be published and which status it gets.

## CR-003 — Live Travel Intelligence (registered 2026-10-12; contracts only)
**Goal.** Keep a published itinerary honest as real-world conditions change: travel times, weather, closures, road conditions, permits, operating hours and place suitability (pets, accessibility).

**Scope now (M1):** data contracts only — `services/api/app/live_intel/contracts.py`, exported to `packages/contracts/live-intel.schema.json`. No provider is called. Routing defaults to a null provider that returns *unknown*.

**Contract rules (enforced in code and tests):**
1. Every fact is wrapped in a `FactEnvelope`: provider, source type, source URL (required when verified and not user-provided), jurisdiction, `checked_at`, `expires_at`, IANA timezone, confidence, verification status, value status.
2. `value_status = unknown` ⇒ no value fields may be set; `known` ⇒ required value fields must be set.
3. Each fact type has a maximum freshness window (route legs 24 h, road conditions 12 h, closures 24 h, weather 48 h, operating hours 7 d, permits 30 d, suitability 90 d).
4. User-provided information can never be `verified`.
5. Validators use a fact only if verified, known, confidence ≥ 0.7, and `checked_at ≤ now < expires_at`; route legs must also match the requested origin/destination and come from a routing provider. Otherwise the item is *unknown*.
6. A failed or unavailable lookup degrades to *unknown*; it is never replaced by generated values.
7. Changes in live facts produce a `TravelAlert` that always requires a user decision; nothing is auto-applied to a published itinerary or booking.

**Deferred until after M1 sign-off:** provider selection and licensing (routing, weather, NPS/state/tribal alerts), verified place identities (needed before routing by name is safe), alert delivery, re-validation of published versions when facts expire, and promotion/demotion between Published – Unverified and Travel-Ready.

## CR-004 — Booking Intelligence (referenced; compatibility only)
Reservation imports, accommodation matching, provider identifiers, hotel and transport recommendations. M1 provides only the private reservation-matching pipeline from CR-005 (§4). No commercial booking API is integrated.

## CR-005 — Global Travel Knowledge Graph and Destination Intelligence (registered 2026-10-12; in M1)
**Goal.** A reusable, destination-independent place registry and source-attributed knowledge base. It underpins itinerary generation, destination identification, accommodation matching, narration, live alerts and replanning.

**In M1 (implemented):**
1. **Canonical place registry.** Every place has a stable UUID and an optional stable slug. Covers 24 place types, from countries, regions and tribal nations through cities, parks, landmarks, trails, parking and airports, to lodging and restaurants. Places also carry aliases (official, alternate, abbreviation, historical, indigenous, misspelling, code), provider identifiers (one provider id → one place), and typed relationships (`located_in`, `part_of`, `near`, `access_point_for`, `parking_for`, `serves`). Containment cycles are rejected.
2. **Place knowledge.** Versioned facts, each with a claim status (`verified`, `disputed`, `folklore`, `unverified`) and a value status (`known` / `unknown`). Every fact carries its source and verbatim evidence, `checked_at`, `expires_at` and confidence.
   - Database constraints enforce: unknown ⇒ no value; verified/disputed/folklore ⇒ source required; verified ⇒ expiry required.
   - Stale facts are served as *unknown*. Disagreeing sources are reported as *conflicting*, never silently resolved.
   - Live values (price, rate, availability) are rejected.
3. **Accommodation catalog.** Linked 1:1 to a place. Records property type (or `unknown`), brand, address, official website, verification status and source. Amenities, parking, accessibility and check-in/out policies are facts. No prices or availability are stored.
4. **Reservation matching.** Imported reservation → extract (structured fields in M1) → search the catalog → rank → user confirms → private link, or a private candidate.
   - Confirmation numbers are stored masked.
   - Reservations and candidates are private to the trip and deleted with it. The shared catalog never references them.
   - Nothing user-submitted is published.
5. **Enrichment adapters.** A provider protocol (discover / fetch) feeds licensing-aware ingest:
   - storage is refused if the licence forbids it, and expiry is capped at the provider's cache limit;
   - attribution is kept, and a refresh is scheduled;
   - a record that matches an existing place only by name becomes a flagged *candidate* — no auto-merge.
   No real provider is connected.
6. **Trip integration.** Stops carry an optional `place_id`. Unresolved names stay valid and visible (`PLACE_UNRESOLVED`, which blocks Travel-Ready). Linking is a manual `resolve_place` edit; parsers and models cannot link. A link to a merged/retired record blocks publishing until the user re-chooses. There is no automatic substitution.
7. **CR-003 compatibility.** `place_status_events` (closure, partial closure, hazard, advisory, reopening) with severity, validity window, source and freshness. Events on an enclosing place apply to the places inside it. Only verified, unexpired events affect validation.
8. **Narration support.** Reusable scripts by variant: short, detailed, family, cultural, geology, audio guide. Each script must cite current, fresh, known facts. Folklore and disputed claims must be labelled. Human approval is required, and freshness is re-checked at play time. Generated text is never approved automatically.
9. **Pilot data.** 28 places, 27 relationships (16 verified) and 8 facts, from official pages fetched 2026-10-12. Every verified claim stores verbatim page text (sentence, heading or address line). Claims without verbatim support are `unverified`, with a curator note. Access and safety facts expire after 7 days, so they must be re-checked before travel. No coordinates, hours, prices or status are seeded. These unsourced trip places stay unresolved: Bellagio, Las Vegas Strip, Kanab Sand Caves, Shell Cave, Wahweap Overlook, Alexis. Rodeway Inn and North Las Vegas Airport are unverified candidates.

**Deferred:** global ingestion, PostGIS geography columns (added once coordinates are sourced), curator UI, free-text reservation extraction (an LLM may propose; deterministic validation decides), and recommendations.

**CR-005 extension: basic curation and unified search/chat** (registered 2026-10-13; designed, **not implemented**). Design: `docs/design/place-search-and-curation.md`.
- Indexed place search on PostgreSQL (`pg_trgm` name/alias index, PostGIS geography once coordinates are sourced, ancestor closure table), feeding the existing deterministic ranker.
- Audited curator endpoints: sources with content hashes, facts and re-checks, aliases, relationships, merges, candidate promotion to *candidate* only.
- One `/assist` entry point that routes to existing typed itinerary proposals, place search with manual linking, or cited fact answers ("unknown" when no fresh verified source exists).
- Deferred: dedicated search engines, a full curation dashboard, bulk ingestion.

## CR-006 — Customer Dashboard, Travel Memories and Expense Tracking (registered 2026-10-12)
Dashboard (upcoming / active / past trips, memories, expenses, reservations, alerts, profile and settings). Private memories: photos, notes, favourite places, timeline. Expenses: budget vs. actual, categories, multiple currencies, manual and booking-related entries. Reuses existing trip, place, reservation and user ids. Private by default.
**In M1:** `GET /v1/me/dashboard` only. It groups the user's trips by phase from existing data and marks memories, expenses and alerts as not available. No new tables.
**Deferred:** everything else, to its own milestone (M5).

## CR-007 — Billing and Payment Integration (registered 2026-10-12; design only)
A provider-independent billing interface. Payments to AI Trip Companion are kept strictly separate from payments to travel providers. Future subscriptions must comply with Apple App Store / Google Play billing rules where applicable. Raw card details are never stored (tokenised provider references only).
**No live charges, refunds or subscription activation** without explicit authorization. Nothing is implemented in M1.

## Scope freeze (2026-10-12)
The approved product scope is CR-003 through CR-007 plus M0–M4. No features beyond it. Architecture constraints:
- one reusable global backend;
- region-independent logic;
- a shared canonical destination database;
- regional data added incrementally;
- no unnecessary microservices.

## Acceptance gates
CI green; independently reviewed; no critical/high findings; seeded trip detects incorrect weekdays; flight and tour fixed; unknown facts are not presented as verified; no silent changes to user bookings.
