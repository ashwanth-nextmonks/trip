# ADR 0001 — M1 foundations

Status: accepted (product owner approval 2026-10-12). Date: 2026-10-12.

## Decisions
1. **Persistence.** SQLAlchemy 2 + Alembic. PostgreSQL + PostGIS is the production target. SQLite is used for local unit tests because Docker/Postgres are unavailable on the primary dev machine. CI runs the full suite and migrations on `postgis/postgis:16-3.4`. Not yet exercised on Postgres: row locks under concurrency, JSONB queries, PostGIS geography columns (deferred until verified place identities exist).
2. **Itinerary versions are immutable JSON snapshots** (`trip_versions.content`, JSONB on Postgres), each with a SHA-256 content hash. This deviates from the normalized `itinerary_stops` table in ARCHITECTURE.md; snapshots make immutability, hashing and diffs simpler. Revisit if stop-level queries are needed.
3. **Raw imports are append-only** and hashed byte-for-byte. `.gitattributes` keeps `fixtures/**` binary so line-ending conversion cannot change the hash. Immutability is enforced in the ORM; Postgres triggers are a follow-up.
4. **Hard bookings live outside versions.** Versions reference bookings by id per day. No edit op can address a booking. Only the user can confirm a booking's timezone, through a dedicated, audited endpoint that never changes its time or date. Changes after publication mark the published version stale.
5. **Version statuses:** Draft → Published – Unverified | Travel-Ready (plus Original import, Rejected, Superseded). Publishing requires `approve: true`, `expected_revision` and `content_sha256`. Validators re-run in the same transaction. The server decides the status.
6. **One closed edit-op schema** for manual edits, the rule parser and any AI model, with per-origin permissions. Models may only add, remove, move and reorder stops: no times, zones, durations or free-text notes. AI-added places block publishing until the user confirms them.
7. **AI:** a deterministic mock model behind a `ModelClient` protocol. Model output is untrusted JSON, and clarifications are never relayed verbatim. Consent is granular (`ai_edit_proposals`, `share_profiles_with_ai`), bound to an exact text hash and policy version, and revocable (revoking rejects pending AI proposals). Ages, allergies and diet are never sent to a model.
8. **Authentication:** a development-only `X-Dev-User` header. Refused unless `APP_ENV` is explicitly `development` or `test`. The default is `production`, which refuses to start with dev auth.
9. **Writes** need an `Idempotency-Key` (24 h TTL, trip-scoped, purged on deletion) and optimistic concurrency via revision numbers.
10. **Timezones:** IANA via `zoneinfo` + `tzdata`. DST gaps and folds are rejected. The Arizona/Navajo advisory is detected by zone behaviour, so aliases cannot bypass it. No place-to-zone mapping is assumed: the user confirms each fixed time's clock.
11. **Mobile:** Expo SDK 54, expo-router, EAS profiles (development, development-simulator, preview, production) with a dev client. The offline copy uses expo-sqlite kv-store and is read-only. No location, background or notification permissions in M1.

## Consequences
- Travel-Ready cannot be reached until CR-003 sources exist; the fixture publishes at best as Published – Unverified.
- `ROUTING_UNKNOWN` needs acknowledgement (one tap per group) instead of blocking outright. The alternative would make publishing impossible without a routing provider.
- Bundle identifiers (`com.example.aitripcompanion`) are placeholders until the owner chooses real ones.
