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

## Acceptance gates
CI green; independently reviewed; no critical/high findings; seeded trip detects incorrect weekdays; flight and tour fixed; unknown facts are not presented as verified; no silent changes to user bookings.
