# Implementation status (updated 2026-10-13, branch `feat/m0-m1`)

**Latest acceptance report:** [acceptance/M1_ACCEPTANCE_REPORT.md](acceptance/M1_ACCEPTANCE_REPORT.md) (end-to-end demo on a real API, full gate on SQLite **and PostgreSQL 16.2**, blocked items, risks, next ticket).

**Milestone:** M1 (conversational itinerary planning) is implemented and has been independently reviewed. **It is awaiting human sign-off.** M0 items that need credentials or infrastructure are listed under *Blocked*.

## Implemented and verified by automated tests
**Backend** (`services/api`):
- Immutable byte-exact import, deterministic version 1, and SQLAlchemy/Alembic persistence (2 migrations).
- Traveler profiles with hard delete, granular revocable AI consent, and versioned drafts with human-readable diffs.
- Rule-based and mock-AI proposals through one closed edit-op schema; manual edits.
- Deterministic validators gate publishing. Statuses: Draft / Published – Unverified / Travel-Ready.
- Hard fixed times are immutable through edits, and confirmed clocks are immutable. Approval stores a bookings snapshot.
- Arizona/Navajo DST advisory, DST gap/fold rejection, idempotency, optimistic concurrency.
- Dev-only auth (fails closed), retention purge, and CR-003 data contracts.

**Mobile** (`apps/mobile`):
- Trip list and overview, the draft editor (change requests, manual edits, clock confirmation, diff, issues, explicit approval), travelers, AI permissions, history, original import.
- Read-only offline copy with retention, delete trip and delete-all-data, and SOS on every screen.

**Tooling:** git with byte-exact fixtures, ruff/mypy/pytest, eslint/jest-expo, a GitHub Actions workflow (backend, Postgres/PostGIS, mobile, audit, manual EAS job), EAS profiles, env examples, docker-compose, and generated contracts.

## Commands run (final state) and actual results
| Command | Result |
|---|---|
| `ruff check .` / `ruff format --check .` | All checks passed / 41 files already formatted |
| `mypy app` (strict) | Success: no issues found in 20 source files |
| `python -m pytest` (services/api) | **505 passed**, 2 warnings (incl. 146 M1 QA + 153 CR-005 QA tests). Warnings: alembic cannot reflect the expression index `uq_place_fact_current_per_source` on SQLite (index verified created via `sqlite_master`) |
| `python -m pytest ../../tests` | 3 passed |
| `alembic upgrade head && alembic check && alembic downgrade base` (SQLite) | Upgrade 0001→0002→0003, no drift, downgrade OK |
| `python scripts/seed_places.py` (twice) | `{providers: 4, sources: 11, places: 28, relationships: 27, facts: 8}` then all zeros (idempotent) |
| `scripts/export_contracts.py --check` | contracts up to date |
| `pip-audit -r requirements.txt` | No known vulnerabilities found |
| `npm run lint` / `npm run typecheck` | exit 0 / exit 0 |
| `npx jest --ci` | **22 passed** (5 suites) |
| `npx expo-doctor` | 18/18 checks passed |
| `npm run bundle:check` (expo export android + ios) | Both Hermes bundles built (JS only; **not** a native build) |
| Secret scan of the bundle | No server secrets found |
| `npm audit --audit-level=critical` | exit 0; 65 advisories (0 critical, 46 high, 19 moderate) — see SECURITY_DEPENDENCIES.md |
| Live smoke test (uvicorn + migrated SQLite) | health OK; import OK; 29 publish blockers on import; 401 without auth |

## WP-01 — backend CI green (branch `wp1/backend-ci-green`, 2026-12-12/13, not pushed)
**Verified CI facts (before WP-01):** GitHub Actions run 48993543805 on `main` (f28f42d) failed.
- **Job "backend":** 4 failed, 624 passed. The 4 were curation/places tests whose fixed 2026-10 dates had expired against the real clock.
- **Job "backend on PostgreSQL/PostGIS":** `alembic check` reported `remove_table` for 37 PostGIS/tiger/topology tables in the `postgis/postgis:16-3.4` image (plus `remove_index` for indexes on them). pytest on Postgres never ran.

**Fixes:**
- **App clock.** All app reads of "now" go through `app/clock.py`. Tests freeze or shift it. `TRIP_FAKE_NOW` only works with `APP_ENV=test`; `create_app` refuses to start with it in any other environment.
- **Freshness rules unchanged.** Stale facts are still served as unknown.
- **The "order-dependent" routing QA failure was a random-ID collision.** The test checked that `4321` is not a substring of the response, and generated uuids/fingerprints contained `4321` in 0.8–1.5% of fresh trips (measured over 2000). The check now ignores uuid and hex-digest tokens; real leaks are still caught.
- **Alembic filter.** `app/migration_filters.py`, used by `alembic/env.py` and `tests/test_migrations.py`, ignores only those PostGIS-owned tables; drift tests prove our own tables are still compared.
- **Guard against recurrence.** `tests/test_clock_guard.py`:
  - a static scan: app/ and scripts/ read the clock only through `app.clock`;
  - the time-sensitive modules run in a subprocess under `TRIP_FAKE_NOW` 2026-09-01 and 2027-06-01.
- **New CI step.** The CI `backend` job also runs the full suite under 2027-06-01.

**Local results** (Windows, Python 3.11.9, SQLite; services/api):

| Command | Result |
|---|---|
| `ruff check .` / `ruff format --check .` / `mypy app` | exit 0 / 71 files already formatted / no issues in 35 source files |
| `python -m pytest` (run twice) | **691 passed** both times (17m38s, 17m54s) |
| `python -m pytest ../../tests` | 3 passed |
| `alembic upgrade head; alembic check; alembic downgrade base` (SQLite) | exit 0; "No new upgrade operations detected." |
| `scripts/export_contracts.py --check` | contracts up to date |
| `test_partial_routing_outage_flags_exactly_the_failed_legs` alone | 1 passed |
| `TRIP_FAKE_NOW=2026-09-01T12:00:00Z python -m pytest` | **691 passed** (18m04s) |
| `TRIP_FAKE_NOW=2027-06-01T12:00:00Z python -m pytest` | **691 passed** (17m35s) |

**Not verified:**
- **Postgres.** Docker is not installed on this PC, so the filter and the first pytest-on-Postgres run are proven only once the CI job "backend on PostgreSQL/PostGIS" runs on the PR.
- **`pg_trgm`** presence on the CI image is not recorded yet.

## Controlled sprint after conditional M1 sign-off (2026-10-21)
M1 is conditionally signed off. It is **not** approved for production or for use on physical devices. No new product features were added.

- **Workstream A (security and mobile readiness).** Commits `c1fb5d9` and `10ca744`.
  - decode-uri-component DoS (GHSA-vcc3-ghjq-m6fr): a vendored CommonJS build of the fixed 0.5.0, plus an incoming-link length cap.
  - Deep-link ids are validated before they reach API paths.
  - CI guard on the override, and a Windows emulator guide.
  - Details: [SECURITY_DEPENDENCIES.md](SECURITY_DEPENDENCIES.md), [RUN_WINDOWS.md](RUN_WINDOWS.md) §3a.
- **Workstream B (T-CR005-C1 minimal curation).** Migration 0004.
  - Contents: source registration with content hashes; licence-gated snapshots; fact proposals; an admin-only review queue; explicit four-eyes approval; revision history; freshness policy; conflict and value-change acknowledgement; curation audit log.
  - Runbook: [CURATION.md](CURATION.md).
- **Workstream C (basic customer search).** Migration 0005.
  - Search covers places, aliases, landmarks and accommodations, with spelling tolerance (including fuzzy word containment).
  - Results are ranked, with name-match confidence, sources and verified/unverified containing areas.
  - Hotels and airports are never auto-selected and always carry disambiguation guidance.
  - The capabilities probe is limited to curation roles.
  - `POST /v1/trips/{id}/assist` routes text to the *existing* proposal flow or to search; it never applies or links anything.
  - Mobile adds a "Search places" screen. Operations: `scripts/reindex_search.py [--check]`.
- **Android launch (2026-10-22):** JDK 17 installed. The Expo development build was built and installed on three Android 17 emulators. The smoke test of the existing features passes. Evidence: [acceptance/android/](acceptance/android/).
- **Offline trip package (2026-10-22):**
  - A user-controlled download of the itinerary, places and bookings: versioned manifest, per-part SHA-256, atomic activation, resumable downloads, storage checks, freshness warnings.
  - Encrypted at rest with a per-trip key; crypto-shredding on removal; retention 30 days after the trip.
  - Tested on emulators.
  - Maps and audio are not included (blocked on a licensed provider and approved narration).
  - Design: [OFFLINE_PACKAGE.md](OFFLINE_PACKAGE.md). Phone instructions: [PHONE_PILOT.md](PHONE_PILOT.md).
- **Not verified:**
  - Any physical phone; iOS (no Mac and no EAS account).
  - PostGIS and pg_trgm (absent from the local PostgreSQL 16.2 build).
  - CI (there is still no remote).

## CR-005 — canonical place registry (added to M1, 2026-10-12)
- **Implemented:**
  - Shared place graph: places, aliases, provider ids, typed relationships, versioned source-attributed facts, accommodations, place status events (CR-003), narration scripts.
  - Private reservation matching and private candidates.
  - Licensing-aware enrichment adapter interface (no live providers).
  - Trip stops link to places only through a manual `resolve_place`.
  - Curated pilot catalog; migration 0003; read-only catalog API.
  - Minimal CR-006 `/v1/me/dashboard`. CR-007 is design only.
- **Pilot catalog:**
  - Contents: 28 places, 27 relationships (16 verified), 8 facts, from 11 official/listing pages fetched 2026-10-12.
  - Evidence rules: verified claims store verbatim page text; everything else is `unverified`, with a curator note. No coordinates, hours, prices or status are seeded.
  - Not proven: no page snapshots or content hashes were stored, so the verbatim quotes cannot be re-proven from the repo. Re-check them before expiry (7 days for access and safety facts, 30 days otherwise).
- **Reviews:**
  - Reviewer found 3 high and 7 medium issues. Privacy audit found 3 medium. Provenance audit found 2 high issues plus several over-claims. QA found 5 bugs in 153 tests.
  - All confirmed critical, high and medium findings are fixed with regression tests (`tests/test_places_review.py`, `tests/qa/test_qa_places_*.py`). Over-claimed fixture entries were downgraded or re-sourced through a second fetch.
- **Known limits:**
  - Matching loads the whole catalog per request (fine for the pilot; needs an indexed prefilter before regional data grows).
  - Curation is code-only (no curator role or API).
  - Dashboard phase uses the server date.
  - An idempotency key reused with a different confirmation number sharing the last 4 digits is treated as a replay.
  - Postgres behaviour is unverified locally (CI job defined, never run).

## Independent reviews
Five passes ran: reviewer ×3, data-verifier, safety-privacy-reviewer, QA engineer.
- **Fixed with regression tests:** every confirmed critical, high and medium finding.
- **Final verification:** no critical or high findings remained. Its two medium findings (retention script import path, device-copy sweep) were fixed afterwards.

**Open low-severity items:**
- The Arizona/Navajo advisory also fires for pure-Utah Denver items during DST. This adds one acknowledgement tap per fixed time and is deliberately conservative.
- `CLOCK_SKEW` accepts route facts dated up to 5 minutes in the future.
- "Delete all my data" is unavailable offline.
- Copies saved before the cache index existed are not swept. This only affects dev installs from earlier today.
- Preview and production builds need an https `EXPO_PUBLIC_API_URL` before they can reach a server. Until then they fail closed by design.
- Multi-button `Alert` dialogs do not work on react-native-web. Web is out of scope; Android and iOS are the targets.

## Blocked — NOT verified
- **Android and iOS native builds:** no Android SDK or Java on this machine, iOS needs macOS or EAS, and there is no `EXPO_TOKEN` or Apple Developer account. The CI `native-builds` job is reported as blocked.
- **CI:** superseded. CI now runs on GitHub; see the WP-01 section above (run 48993543805 on `main` failed before WP-01; the WP-01 branch has not been pushed).
- **PostgreSQL:** full suite (509 passed), migrations and seed verified on PostgreSQL 16.2 via a local `pgserver` instance (2026-10-13). **Not verified:** PostGIS and `pg_trgm` (not in that build), row locking under concurrent load, the CI Postgres job (never run).
- **Physical devices:** no testing of SOS `tel:` handoff, touch targets, offline storage, or Alert dialogs.
- **Real LLM:** none wired. Only a deterministic mock and a scripted adversarial client have been tested.
- **Retention job scheduling and production authentication:** not configured.

## Data the app does not know (shown as unknown or blocking; never guessed)
- Whether 2026-10-27 is Tuesday (calendar) or Monday (import label). The user must confirm the date.
- Which clock each fixed time uses, including the Lower Antelope Canyon 08:30 / ~09:00 times (Arizona vs Navajo Nation).
- All travel times, buffers, closures, weather, permits, opening hours and place identities. No provider is connected.
- Overnights for Days 1 and 3, and the meaning of "Alexis" on Day 4.
- Whether any user-declared fixed time is an actual reservation.

## Human decisions needed before M2
1. M1 sign-off.
2. Expo SDK upgrade, which is the fix path for the npm highs.
3. Real bundle identifiers.
4. Routing, weather and alert providers and their licensing (CR-003).
5. Production authentication.
6. Hosting with HTTPS.
7. Booking-correction workflow design.
8. Whether the Utah-wide Arizona advisory should be narrowed once verified place identities exist.
