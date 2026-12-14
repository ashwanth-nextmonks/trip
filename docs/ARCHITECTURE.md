# Cross-platform implementation architecture (decision record)

## Monorepo
- `apps/mobile`: Expo Router + React Native + TypeScript; Android and iOS EAS development builds.
- `services/api`: **one** FastAPI service (a modular monolith; no microservices), Pydantic, SQLAlchemy 2, Alembic. Modules:
  - `app/engine` — deterministic trip engine: content, ops, validators, diff, timezones.
  - `app/proposers` — rule parser and AI boundary.
  - `app/ai` — pluggable LLM provider seam: provider protocol, registry (`AI_PROVIDER`), usage caps (ADR 0005).
  - `app/auth.py` — `TokenVerifier` seam: dev header or OIDC bearer tokens (ADR 0005).
  - `app/places` — CR-005 place registry, matching, enrichment, reservations, narration.
  - `app/live_intel` — CR-003 contracts.
- `packages/contracts`: generated OpenAPI and JSON schemas; CI checks for drift.
- `fixtures`: the immutable imported user itinerary, plus the curated `places/pilot_catalog.v1.json`.
- `tests`: fixture regression; contract, integration, QA property/adversarial and migration tests.

## Mobile
- Expo Router navigation.
- User-controlled offline trip package (`trip-offline-package/1`) in app-private SQLite, encrypted per trip; see docs/OFFLINE_PACKAGE.md. The earlier automatic kv-store snapshot is retired.
- Accessible large controls; SOS on every screen.
- Choose a map SDK only after proving Android/iOS compatibility, offline licensing and background requirements with pinned versions.

## Backend API (/v1)
- **Trips:** import, versions, ops, proposals, validation, acknowledgements, publish/reject.
- **People and permissions:** travelers, consents.
- **Places and bookings:** bookings (timezone confirmation), reservations (private matching), places (read-only catalog search/detail/narration), place-suggestions.
- **Offline support:** offline-package manifest and parts; `GET /trips/{id}/status` gives owner-only positive confirmation that a trip is active or was deleted on this server (content-free tombstone + server instance id; anything else is 404). See ADR 0003.
- **Account:** me/dashboard, deletion.
- **Rules:** writes need idempotency keys and revision numbers. Publishing requires explicit approval with a content hash. Dev header auth is development-only; an OIDC bearer-token verifier exists but has no provider wired, so production auth is still required before deployment (ADR 0005).
- **Identity (one authority per layer, ADR 0004/0005, [AUTH_INTEGRATION.md](AUTH_INTEGRATION.md)):**
  - Server: the `current_user` dependency yields the internal `users.id`. It uses the dev header in development/test and a verified OIDC bearer token otherwise.
  - Server: `GET /v1/session` returns that id with the server instance id and `auth_mode` (`dev` | `oidc`).
  - App: one `AuthClient` interface and factory, one session state machine (`none`, `offline_trusted`, `verified`, `rejected`, `signed_out`) and one request path.
  - Offline copies are bound to (API URL, owner, server instance) and authorized before decryption.
- **AI (ADR 0005):**
  - `AI_PROVIDER` selects a registered provider or `disabled`; `mock` exists only in development/test.
  - Consent is per account, trip, provider, policy and text version. It is checked before any usage is reserved or any call is made.
  - Caps: a per-user request rate and a global monthly token budget; in-flight calls count at their maximum.
- **Migrations:** see [MIGRATIONS.md](MIGRATIONS.md) (graph, renumbering, preserved data per upgrade path).

## Data (PostgreSQL + PostGIS target; SQLite for unit tests)
- **Trip domain:** users, trips, raw_imports (immutable), bookings (fixed times), trip_versions (immutable JSON snapshots after Draft), traveler_profiles, ai_consents (bound to the AI provider), ai_usage (rate and budget accounting, no content), edit_proposals, acknowledgements, audit_events, idempotency_records, trip_tombstones (trip id, owner, deleted_at; no content; 400-day retention), server_instance (singleton random id for this database).
- **Shared destination graph (CR-005):**
  - **Identity:** places (stable id, type, status `active | candidate | merged | retired`, coordinates only with a sourced fact), place_aliases, place_external_ids.
  - **Graph and knowledge:** place_relationships, place_facts (versioned, claim status, provenance, freshness), accommodations, place_status_events (CR-003), narration_scripts.
  - **Provenance:** data_providers (licence terms), sources.
- **Private links into the graph:** place_candidates, reservation_imports, reservation_matches. These reference the shared graph; the graph never references them. They are deleted with their trip or user.
- **Future (CR-006/CR-007, not created yet):** memories, media and expense tables keyed by trip_id/place_id/user_id. A billing_accounts table holding provider tokens only. Payments to the app are kept apart from traveler-to-provider payments.
- **Timezones:** IANA zones per fixed time, confirmed by the user. Arizona/Navajo advisory. Timezone-aware UTC timestamps.

## Intelligence boundary
- LLM outputs are structured proposals only, in a closed op schema. Models cannot set times, zones or notes, and cannot link places.
- The model sits behind an `LLMProvider` chosen by `AI_PROVIDER` (`mock` default, or `disabled`). Disabled mode, an exhausted monthly budget and per-user rate limits are explicit "AI unavailable" states; the manual and rule-based flows never depend on AI.
- Validators reject:
  - infeasible schedules and missing routing data;
  - changed bookings;
  - unresolved, invalid or merged place references;
  - stale facts;
  - unverified live events.
- If authoritative data is unavailable: show unknown, never fabricated certainty.

## Safety and privacy
- Opt-in narration with passenger/parked controls (M3).
- No location collection in M1.
- Hard deletion of trip, account and on-device copies; retention purge job.
- API keys backend-only.
- Shared catalog content never includes private reservation data.

## CI gates
- Backend: lint, typecheck, tests (SQLite and Postgres/PostGIS), migrations (upgrade/check/downgrade), contract drift.
- Mobile: lint, typecheck, unit tests, expo-doctor, Android/iOS bundles.
- Dependency audit.
- EAS native builds: manual, credentials required. If credentials are unavailable, report blocked, not passed.
