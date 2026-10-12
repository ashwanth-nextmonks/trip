# Cross-platform implementation architecture (decision record)

## Monorepo
- `apps/mobile`: Expo Router + React Native + TypeScript; Android and iOS EAS development builds.
- `services/api`: FastAPI + Pydantic + SQLAlchemy + Alembic.
- `packages/contracts`: OpenAPI-generated typed client and JSON schemas; generation checked in CI.
- `packages/trip-engine`: deterministic itinerary feasibility checks (backend authoritative).
- `fixtures`: immutable imported user itinerary, including conflicting dates.
- `tests`: fixture regression, contract, integration, GPS simulation, offline and end-to-end tests.

## Mobile
Expo Router navigation; TanStack Query for server state; Zustand for transient trip UI; SQLite for itinerary/offline queue; secure storage for tokens; accessible large controls. Choose map SDK only after proving Android/iOS compatibility, offline licensing, and background requirements with pinned versions. Navigation may deep-link to installed navigation app in v1.

## Backend services
`/v1/trips` CRUD; `/v1/trips/{id}/import`; `/validate`; `/itineraries`; `/replan/preview`; `/replan/commit`; `/places/{id}/facts`; `/guide/{id}`. `preview` must never mutate confirmed reservations. Request idempotency keys for writes; revision numbers for optimistic concurrency; server-side authentication and authorization.

## Data
PostgreSQL + PostGIS: users, trips, traveler_profiles, bookings, places, place_facts, fact_sources, trip_versions, itinerary_stops, trip_events, offline_manifests. Keep raw import immutable. Separate user-entered, authoritative verified, and inferred data. Facts have source_url, source_type, checked_at, expires_at, verification_status, and jurisdiction. Use IANA zones per stop and timezone-aware UTC timestamps; Navajo Nation DST requires coordinate-aware resolution.

## Intelligence boundary
LLM outputs structured proposals only. Validators reject infeasible schedules, missing routing data, changed confirmed bookings, unsupported opening hours, unsafe restrictions, and conflicting timezone conversions. Replanning returns a diff and reasons; explicit user approval commits. If authoritative data is unavailable, mark unknown and offer a conservative alternative, never fabricated certainty.

## Safety and privacy
Never autoplay disruptive narration while driving; opt-in narration with passenger/parked controls. GPS permissions scoped and revocable; offline encryption strategy and retention limits; API keys backend-only; rate limits and audit logs; secure user deletion. Accessibility and battery usage tested on both OSes.

## CI gates
Backend lint/typecheck/tests; mobile lint/typecheck/unit tests; API schema diff; fixture invariants; dependency/security checks; Android and iOS build smoke tests; E2E in simulators, plus real-device signoff for GPS/background audio/offline maps. If build credentials are unavailable, report blocked, not passed.
