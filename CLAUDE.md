# AI Trip Companion — engineering contract

Build a destination-independent, Android-and-iOS-from-day-one React Native/Expo app backed by FastAPI, PostgreSQL/PostGIS, and a deterministic itinerary validation engine. The first fixture is a seven-day Las Vegas–Utah–Arizona trip on October 21–27, 2026.

## Non-negotiable rules
- Never fabricate a POI, operating hours, permits, trail access, weather, driving time, safety status, booking or GPS location. Unknown means `unknown`, not `true`.
- Store source provenance, `checked_at`, timezone, confidence and expiry for every external fact. Distinguish user-provided planned times from verified actual times.
- An LLM may propose but cannot approve route feasibility, booking changes, safety decisions or external facts. Deterministic validators gate publishing.
- All trip timestamps are ISO 8601 with IANA timezone; use America/Los_Angeles and America/Denver and explicitly model Arizona's DST exception.
- Preserve immutable imported itinerary and produce versioned corrections with a human-readable diff. Never overwrite confirmed bookings automatically.
- Route times must come from a licensed routing provider; in offline/unavailable mode display unknown rather than guessed values.
- Never encourage phone interaction while driving; provide audio-first, passenger-friendly controls.
- Avoid storing precise location longer than needed; obtain permissions, implement deletion, secure API keys server-side.
- Do not use `--no-verify`, suppress test failures, silently skip tests, or declare success without command output.

## Workflow
1. Read docs/PRD.md and fixtures/vegas_2026.json.
2. Write an implementation plan with acceptance criteria.
3. Implement one vertical slice at a time: import -> validation -> itinerary UI -> replanning -> narration -> offline/live mode.
4. Run lint, typecheck, unit, API contract, integration and E2E checks for affected slices.
5. Request independent review from reviewer and QA agents. Resolve findings before merging.
6. Report commands executed, results, limitations, unverified data and next actions.

## Definition of done
- Tests pass in CI, no unresolved critical/high safety findings, zero invented external facts in seeded tests, accessibility checks, offline failure behavior, timezone and booking invariants pass.
- Manual device testing required for GPS, background location, audio focus, notification permissions and offline map licensing. Simulation is not evidence of real device behavior.

## Cross-platform requirements
- Both Android and iOS builds must compile before declaring a milestone complete; platform-specific permission flows require physical-device verification.
- Use Expo development builds when native map/background location functionality is required; do not assume Expo Go supports all native features.
- Never expose model or routing API secrets in the client.
- No automatic location collection until explicit permission; no automatic voice interruptions while driving.
- A failed source lookup cannot be replaced by generated travel facts.
