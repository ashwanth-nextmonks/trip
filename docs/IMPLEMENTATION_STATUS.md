# Implementation status (updated 2026-12-13, branch `wp2/mobile-security-and-list-refresh`)

**Current state (2026-12-13):**
- M1 is conditionally signed off (2026-10-21). It is not approved for production or physical-device use (see the sprint section below).
- WP-01 (backend CI green) was merged to `main` via [PR #1](https://github.com/ashwanth-nextmonks/trip/pull/1) at `38305c7`.
- CI on `main` @ `38305c7` ([run 49120970260](https://github.com/ashwanth-nextmonks/trip/actions/runs/49120970260)): "backend", "backend on PostgreSQL/PostGIS" and "mobile" passed. "dependency audit" failed on the critical cross-spawn advisory; WP-02 (below) fixes this locally, but it has not yet run in CI.
- Work plan: [MVP_PLAN.md](MVP_PLAN.md).

**Latest acceptance report:** [acceptance/M1_ACCEPTANCE_REPORT.md](acceptance/M1_ACCEPTANCE_REPORT.md) (end-to-end demo on a real API, full gate on SQLite **and PostgreSQL 16.2**, blocked items, risks, next ticket).

**Milestone:** M1 (conversational itinerary planning) is implemented and has been independently reviewed. It was conditionally signed off on 2026-10-21; see "Current state" above. M0 items that need credentials or infrastructure are listed under *Blocked*.

## WP-PROVIDERS-INTEGRATION (branch `wp-arch/providers-integration`, 2026-12-14, not pushed)
- **What:** the AI-provider and OIDC seams from `wp-arch/providers` (8 commits, `c94232a..654d6db`, unchanged) were merged into `main` after PR #2 (`4d78239`) with a `--no-ff` merge (`9ed976f`), followed by fix, test and doc commits.
- **Design:** decisions are recorded in the [ADR 0005 addendum](adr/0005-pluggable-ai-and-auth-providers.md#addendum-2026-12-14-wp-providers-integration), [AUTH_INTEGRATION.md](AUTH_INTEGRATION.md) and [MIGRATIONS.md](MIGRATIONS.md).
- **Renumbering:** the provider migration became `0007` and its ADR became `0005`.
- **Traceability** (each requirement → its tests):

  | Requirement | Tests |
  |---|---|
  | One AuthClient, factory, OIDC port | `auth.test.tsx`, `authQa.test.tsx`, `providersIntegration.test.ts`, `integrationReviewQa.test.tsx` |
  | Internal account id, `/v1/session` (dev and oidc), no override, contract enum | `test_providers_integration.py`, `qa/test_qa_integration_review.py`, `test_session.py`, `test_auth_oidc.py` |
  | Production fail-closed, dev auth refused, mock AI only in dev/test, misconfiguration | `test_config_boot.py`, `test_providers_integration.py`, `qa/test_qa_providers_auth.py`, `releaseAuthGuard*.test.ts`, `providersIntegration.test.ts`; native step 9 |
  | Offline cold start, switching, sign-out, expiry, rejection, legacy recovery, confirmed deletion | the accepted offline suites (unchanged, all passing), `integrationReviewQa.test.tsx`; native steps 1–7 |
  | Erasure race (privacy review M3) | `accountErasureRace.test.tsx`, `sessionRejectionGate.test.tsx` |
  | Consent isolation, switching, re-consent, before-dispatch | `test_ai_providers.py`, `qa/test_qa_providers_integration.py` |
  | Usage caps under concurrency (SQLite and PostgreSQL) | `qa/test_qa_providers_integration.py`, `test_ai_providers.py` |
  | Migration paths A–E | `test_migration_acceptance.py`, `test_migrations.py` |
  | AI disabled/mock shown truthfully on device | `integrationReviewQa.test.tsx`; native step 8 |

- **Native:** [acceptance/providers-integration/](acceptance/providers-integration/README.md). This is emulator evidence only; iOS was not run.
- **Open, before connecting real providers:**
  - Decide the token-refresh fingerprint approach.
  - Decide the `typ`/`azp` checks.
  - Decide how failed or timed-out calls are accounted for.
  - Decide whether the derived OIDC id (`oidc_` + hash) is acceptable or an opaque id is needed.
  - Schedule the retention job.
  - Do physical-device verification.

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
- Read-only offline copy (never deleted because of the trip's age; old copies get a storage suggestion), delete trip and delete-all-data, and SOS on every screen.
- Offline copies are removed only after a confirmed deletion from the server they came from; otherwise the app keeps them and asks (WP-OFFLINE, below).

**Tooling:** git with byte-exact fixtures, ruff/mypy/pytest, eslint/jest-expo, a GitHub Actions workflow (backend, Postgres/PostGIS, mobile, audit, manual EAS job), EAS profiles, env examples, docker-compose, and generated contracts.

## M1 acceptance run (2026-10-13), historical
Superseded counts: see WP-01 (backend) and WP-02 (mobile, npm audit) below for current results.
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

## WP-OFFLINE — confirmed deletion of offline copies (branch `wp2/mobile-security-and-list-refresh`, 2026-12-13, not pushed)
- **Problem:** the app removed an offline copy (and its saved bookings) when the trip was missing from `GET /v1/trips` or a trip route answered 404. Neither proves a deletion (different server or account, reset database, partial list, bug).
- **Backend half** (commits `da8e710`..`f8924a7`): content-free tombstones, a server instance id, and `GET /v1/trips/{id}/status`. See [ADR 0003](adr/0003-confirmed-deletion-tombstones.md).
- **Mobile half:**
  - Copies record the API base URL, owner and server instance id they were downloaded from (SQLite schema version 1 via `PRAGMA user_version`; older rows are NULL = unknown).
  - `offline/reconcile.ts`: a pure planner (`planReconcile`) and an applier. Removal happens only on `state: "deleted"` from the same URL, owner and instance; every other case keeps the copy and asks inline (Keep / Remove / Decide later), on the trip list, the offline copy screen, the offline panel and the trip screen after a 404.
  - "Keep" decisions are stored next to the copies and cleared when the server state changes, the copy is downloaded again or the copy is removed.
  - WP-OFFLINE-GAPS slices 2-5 (mobile, Jest only): copies are bound to the identity verified by `GET /v1/session` (`src/auth/session.ts`); copies of another owner, URL or instance, or of unknown identity, are locked and never decrypted; sign-out locks at once (files and keys kept); 401/403 locks and persists; offline cold start uses the saved binding. Generic locked rows, Account section (development-only test controls). Not yet verified on a device or emulator; production/preview builds have no sign-in until OIDC, so their copies stay locked. Legacy-copy recovery and the retention change are slices 6–8 (below).
  - WP-OFFLINE-GAPS slices 6–8 (mobile, Jest only):
    - **Legacy copies:** a copy with an unknown identity is recovered only by the explicit "Check if this copy is mine" action. That requires a verified session and the exact same server package, and nothing is decrypted before the copy is bound.
    - **Retention:** the 30-day automatic deletion is replaced by an inline storage suggestion (Keep for 180 days / Remove / Decide later for 30 days). SQLite schema version 2 adds `offline_retention_choices`.
    - **Docs:** [ADR 0004](adr/0004-offline-access-binding.md) and an ADR 0003 addendum. Report and pending native scenarios: [acceptance/offline-gaps/](acceptance/offline-gaps/README.md).
  - `sweep` lost its server-list parameter; the trip screen's 404 deletes nothing; the 30-day retention rule was unchanged at the time (replaced by a storage suggestion in WP-OFFLINE-GAPS slice 7).
  - Rules table: [OFFLINE_PACKAGE.md](OFFLINE_PACKAGE.md#removal-rules-on-the-device-wp-offline).
- **Local results** (Windows; apps/mobile):

| Command | Result |
|---|---|
| `npm run lint` / `npm run typecheck` | exit 0 / exit 0 |
| `npm test` (`jest --ci`) | **260 passed**, 17 suites, exit 0 (157 / 13 before) |
| Mutation checks of the new tests (rule deliberately broken, then restored) | Removing on any `deleted`: 19 failures; removing on 404: 23; ignoring keep decisions: 7; ignoring an instance change: 3; restoring the old 404 deletion on the trip screen: 5 |

- **Not verified:**
  - On an emulator or device, including TalkBack/VoiceOver reading of the question, its live region and the announcements.
  - The SQLite schema upgrade on a device database written by an earlier build (tested on sql.js only).
  - This branch in CI (not pushed); `expo-doctor`, `bundle:check` and `npm audit` were not run for this change.
- **Open questions:** see the WP-OFFLINE report (30-day retention was still automatic, resolved by WP-OFFLINE-GAPS slice 7; 404s carry no instance id, so a database reset that turns a trip into a 404 cannot clear a keep decision; copies saved before this change stay "unknown" (locked since WP-OFFLINE-GAPS) unless the explicit legacy check matches the server's current package).

## WP-02 — mobile security, trip-list refresh, doc sync (branch `wp2/mobile-security-and-list-refresh`, 2026-12-13, not pushed)
- **Critical npm advisory:**
  - cross-spawn 7.0.6 → 7.1.2 by a lockfile-only, in-range update. `package.json` is unchanged.
  - `npm audit`: 53 (1 critical / 6 high / 46 moderate) → 52 (0 / 6 / 46).
  - Details and the remaining-findings table: [SECURITY_DEPENDENCIES.md](SECURITY_DEPENDENCIES.md).
- **Trip list did not refresh after import:**
  - **Root cause:** `TripListScreen` loaded `/v1/trips` only on mount (`useLoad(..., [])`). The index route stays mounted under the expo-router `Stack`, so returning from `/trip/<id>` never refetched. `importPilot` navigated away without reloading. `Screen` was a plain `ScrollView`, so pull-to-refresh did not exist.
  - **Fix:**
    - The list refetches on focus (`useFocusEffect`), after a successful import, and on pull-to-refresh (`Screen` takes optional `refreshing` / `onRefresh`; other screens are unchanged).
    - A failed load shows a "Retry loading trips" button, because a pull gesture is hard to perform with a screen reader.
    - `useLoad` now numbers its requests, so only the latest request writes state; a slower, older response can no longer overwrite a newer list.
    - The rule that only a fresh, successful list may sweep offline copies is unchanged. (Superseded by WP-OFFLINE: a list no longer removes copies at all.)
- **Local results** (Windows; apps/mobile unless noted):

| Command | Result |
|---|---|
| `npm run lint` / `npm run typecheck` | exit 0 / exit 0 |
| `npm test` (`jest --ci`) | **157 passed**, 13 suites (124 at `38305c7`; 131 after `74f61e4` added 7, 150 after QA's `a97223f`, 157 final) |
| New trip-list tests against the pre-fix sources | `tripList.test.tsx` with the three source files checked out from `38305c7`: 6 failed, 1 passed (that one is a guard that is meant to pass before and after). `tripListReview.test.tsx`: 4 of 6 failed before `f371df8`, and the 7th test failed before `70541a7` |
| `npx expo-doctor` | 18/18 checks passed |
| `npm run bundle:check` | Android and iOS bundles exported; `dist/` deleted afterwards |
| `npm audit --audit-level=critical` | exit 0; 52 advisories (0 critical, 6 high, 46 moderate) |
| `npm ci --ignore-scripts && npm audit --audit-level=critical` (scratch copy of package.json, lockfile, vendor/) | exit 0 / exit 0 |
| `npm ls cross-spawn --all` | 7.1.2 only (eslint, @expo/spawn-async, execa) |
| `npm ls decode-uri-component --all --parseable --long` | `0.5.0-cjs.1` only |
| `npx expo install --check` | Dependencies are up to date |
| `python -m pytest` (services/api, `APP_ENV=test`) | **691 passed**, exit 0 (21m27s); no backend changes in WP-02 |

- **Not verified:**
  - This branch in CI (not pushed).
  - The npm 10 `npm ci` against the npm 11-written lockfile after the cross-spawn change.
  - Focus refetch, pull-to-refresh and the retry button on an emulator or device (jest/RNTL only).
  - TalkBack/VoiceOver.
  - Android/iOS native builds.

## WP-01 — backend CI green (branch `wp1/backend-ci-green`, 2026-12-12/13; merged via PR #1 at `38305c7`)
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
- **Postgres.** Docker is not installed on this PC. The CI job "backend on PostgreSQL/PostGIS" passed on PR #1 ([run 49110705597](https://github.com/ashwanth-nextmonks/trip/actions/runs/49110705597)) and on `main` (run 49120970260); that is the only Postgres evidence.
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
  - Encrypted at rest with a per-trip key; crypto-shredding on removal; retention 30 days after the trip (superseded: WP-OFFLINE-GAPS slice 7 removed age-based deletion).
  - Tested on emulators.
  - Maps and audio are not included (blocked on a licensed provider and approved narration).
  - Design: [OFFLINE_PACKAGE.md](OFFLINE_PACKAGE.md). Phone instructions: [PHONE_PILOT.md](PHONE_PILOT.md).
- **Not verified:**
  - Any physical phone; iOS (no Mac and no EAS account).
  - PostGIS and pg_trgm (absent from the local PostgreSQL 16.2 build).
  - CI (no remote at the time; CI now runs on GitHub, see WP-01/WP-02).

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
  - Postgres behaviour is unverified locally; the CI Postgres/PostGIS job has passed since WP-01 (runs 49110705597, 49120970260).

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
- **CI:** runs on GitHub. On `main` @ `38305c7` (run 49120970260), backend, Postgres/PostGIS and mobile pass; dependency audit fails on the critical cross-spawn advisory that WP-02 fixes (not yet run in CI).
- **PostgreSQL:** full suite (509 passed), migrations and seed verified on PostgreSQL 16.2 via a local `pgserver` instance (2026-10-13). The CI Postgres/PostGIS job passes since WP-01. **Not verified:** `pg_trgm` presence on the CI image (not recorded), row locking under concurrent load.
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
1. Final (unconditional) M1 sign-off; it has been conditional since 2026-10-21.
2. Expo SDK upgrade, which is the fix path for the npm highs.
3. Real bundle identifiers.
4. Routing, weather and alert providers and their licensing (CR-003).
5. Production authentication.
6. Hosting with HTTPS.
7. Booking-correction workflow design.
8. Whether the Utah-wide Arizona advisory should be narrowed once verified place identities exist.
