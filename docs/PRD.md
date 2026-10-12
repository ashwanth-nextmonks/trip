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
M1: Trip import, traveler setup, itinerary/day screens, source badges.
M2: Routes, constraints, replanning, timezone/flight/booking regression tests.
M3: GPS/geofences, audio, chat grounded retrieval, offline cache.
M4: Real-device field testing and issue triage.

## Acceptance gates
CI green; independently reviewed; no critical/high findings; seeded trip detects incorrect weekdays; flight and tour fixed; unknown facts are not presented as verified; no silent changes to user bookings.
