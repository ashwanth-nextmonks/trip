# M1 acceptance and next-stage readiness report

Date: 2026-10-13 · Branch: `feat/m0-m1` · Status: **conditionally accepted, not production-approved.** No M2 work started, no deployment, no charges, no emergency contact, no itinerary changes outside the demo trip.

## 1. Demonstrated workflows (real running API, no mocks)
Transcript: [`e2e_transcript.md`](e2e_transcript.md). Script: `services/api/scripts/demo_e2e.py`. `uvicorn` ran on a migrated SQLite file database; the server process was **killed and restarted** before the persistence check.

| Step | Result |
|---|---|
| Load the Vegas trip | Imported byte-exact (sha256 `192147fc8ec44429…`, intact) |
| Inspect Day 7 | Weekday label "Monday" vs calendar Tuesday; 3 stops; 3 fixed times with unknown zones, user-declared |
| Request an edit | "skip Horseshoe Bend" produces a proposal with the typed op `remove_stop` |
| Preview the diff | "Day 7: removed Horseshoe Bend; unchanged fixed time … 08:30 … ~09:00 … 22:00". The draft is unchanged by the preview |
| Reject hard-booking modification | A manual op targeting a booking → **422** (closed schema). "move 22:00 flight to day 6" → **no ops** (`not_found`). Re-confirming a confirmed booking clock → **409** `BOOKING_ALREADY_CONFIRMED`. A stale proposal → **409** |
| Publish before resolving | **409** `VALIDATION_BLOCKED` (weekday, unresolved zones, travel times, buffers) |
| Explicit approval | After the user-equivalent zone confirmations and acknowledgements (**demo inputs, not facts**): `publish` → `published_unverified` (74 unverified items keep it from Travel-Ready) |
| Reload after restart | ✅ plan of record, ✅ status, ✅ content hash, ✅ edit persisted, ✅ fixed times unchanged, ✅ original import intact, ✅ bookings snapshot in approval, ✅ not stale |

**Not demonstrated:** the mobile UI on an emulator or device. There's no Android SDK on this machine, and the project's SDK (54) doesn't match store Expo Go (57). Instructions are in [`../RUN_WINDOWS.md`](../RUN_WINDOWS.md).

## 2. Verified tests (final run after all fixes)
| Command | Result |
|---|---|
| `ruff check .` / `ruff format --check .` | All checks passed / 55 files formatted |
| `mypy app` (strict) | no issues, 28 files |
| `pytest` (SQLite) | **509 passed**, 2 warnings (Alembic can't reflect the expression index on SQLite) |
| `pytest` with `TEST_DATABASE_URL` = **PostgreSQL 16.2** (pgserver, local) | **509 passed**. Caveat: QA tests that build their own app via `fresh_client` still use SQLite |
| `pytest ../../tests` (fixture invariants) | 3 passed |
| Alembic `upgrade head`, `check`, `downgrade base` | Clean on SQLite **and PostgreSQL 16.2** |
| `scripts/seed_places.py` twice on PostgreSQL | 28 places, then all zeros (idempotent) |
| `scripts/export_contracts.py --check` | up to date |
| `pip-audit -r requirements.txt` | No known vulnerabilities |
| Mobile `eslint` / `tsc --noEmit` | exit 0 / exit 0 |
| `jest --ci` | 22 passed |
| `expo-doctor` | 18/18 |
| `expo export` android + ios | both bundles built (**not** native builds) |
| Bundle secret scan | none |
| `npm audit --audit-level=critical` | exit 0 (65 advisories: 0 critical, 46 high, 19 moderate) |

**Found by this round and fixed:**
- **PostgreSQL only:** a NUL byte in a path, query or JSON body caused a 500. It's now rejected at the edge with 422 `INVALID_CHARACTERS`. Regression tests pass on both databases.
- **Lint:** the new demo script failed ruff (fixed).

## 3. PostgreSQL / PostGIS
- **Verified:** PostgreSQL **16.2**, run locally with `pgserver` 0.1.4 in an isolated scratch venv. No system install or admin rights; not a project dependency. Covered: migrations, the full test suite and the seed.
- **Not verified:**
  - **PostGIS:** not in that build. The current schema doesn't use PostGIS yet.
  - **`pg_trgm`:** not in that build, so the search design is untested.
  - Concurrent row locking under load.
- The CI job (`postgis/postgis:16-3.4`) is defined but **has never run**, because the repo has no remote.

## 4. Blocked tests
| Test | Blocker |
|---|---|
| Android and iOS native builds (EAS / `expo run:android`) | No Android SDK or JDK; no Expo account token; iOS needs Apple credentials |
| Physical-device and emulator UI tests (SOS dialer handoff, offline, Alert dialogs, touch targets) | Same, plus Expo Go SDK mismatch (54 vs 57) |
| CI (GitHub Actions) | No git remote |
| PostGIS and `pg_trgm` behaviour | Not available locally |
| Real LLM proposer | None configured (mock only) |

## 5. Security risks (current)
| Risk | Severity | Status |
|---|---|---|
| Dev header authentication | High for any deployment | Fails closed outside development/test. **Production auth required before any deployment** |
| `decode-uri-component` DoS ships in the app (via expo-router) | Moderate | No stable SDK fixes it. Override spike proposed ([SECURITY_DEPENDENCIES.md](../SECURITY_DEPENDENCIES.md)) |
| 46 high npm advisories in build/test tooling | Low runtime exposure (verified not in the bundle) | `npm audit fix` (non-breaking) and an SDK upgrade plan proposed ([expo-sdk-upgrade-plan.md](../design/expo-sdk-upgrade-plan.md)) |
| Device offline copy unencrypted (itinerary only; no profiles or location) | Low | Documented; encrypt before M3 |
| Retention purge job not scheduled | Medium (privacy) | Script exists; scheduling is a deployment task |
| Catalog quotes not re-provable (no page snapshots) | Medium (data integrity) | Content-hash column in the next ticket |
| Idempotency key reused with a different confirmation number sharing the last 4 digits = replay | Low | Documented |

## 6. Remaining unknowns (never guessed; the traveler must supply them)
- **Dates and clocks:**
  - Is the last day **Tuesday 2026-10-27** or **Monday 10-26**? The demo's "calendar date confirmed" was a demo input.
  - Which clock do the Lower Antelope Canyon times (08:30 / ~09:00) use? Navajo Nation (DST) or Arizona?
  - Which zones do the 15:00 arrival and the 22:00 flight use?
- **Places:**
  - Which airport is "Las Vegas airport"? The matcher's top suggestion is North Las Vegas Airport, an unverified candidate, and Harry Reid isn't suggested at all.
  - What is "Alexis"?
- **Lodging:** where are nights 1 and 3? Which property is used in St. George, and which "Rodeway Inn Lake Powell" is it?
- **Bookings:** is any fixed time an actual reservation (operator, confirmation)?
- **Conditions:** all travel times, closures, weather, permits and opening hours. No provider is connected.
- **Catalog:** places not yet sourced (Bellagio, Las Vegas Strip, Kanab Sand Caves, Shell Cave, Wahweap Overlook). Access and safety facts go stale on **2026-10-19**, before the trip ([catalog_review.md](catalog_review.md)).

## 7. Designs delivered for review (not implemented)
- Indexed place search and the CR-005 basic curation and unified search/chat extension: [design/place-search-and-curation.md](../design/place-search-and-curation.md)
- First data provider: [design/provider-adapter-proposal.md](../design/provider-adapter-proposal.md). Wikidata (CC0) first; NPS only after a written licensing review (no terms found on its pages).
- Expo SDK 54→57 plan: [design/expo-sdk-upgrade-plan.md](../design/expo-sdk-upgrade-plan.md)
- Windows run guide: [RUN_WINDOWS.md](../RUN_WINDOWS.md)

Roadmap unchanged: CR-003 (M3), CR-004 (M2/M6), CR-006 (M5) and CR-007 (M6) remain as previously agreed. No new features were added in this round; the one code change is the NUL-byte input fix.

## 8. Exact next implementation ticket
**T-CR005-C1: Curation API slice 1 (fact re-check and source capture).** Chosen first because the pilot's access and safety facts go stale on 10-19, and the catalog can't be maintained without code edits today.

**Scope**
- `curator` flag on users. Dev header only in development/test. A production role waits for production auth.
- `POST /v1/curation/sources`: register a fetched document (provider, URL, `retrieved_at`, `content_sha256`). This needs a migration adding `sources.content_sha256`.
- `POST /v1/curation/places/{id}/facts`: add or re-check a fact through the existing `add_fact`, so the licensing, verbatim-evidence, expiry and versioning constraints all apply.
- `GET /v1/curation/queue`: stale and soon-stale facts, unverified relationships, pending candidates, flagged duplicates.
- Audit events for every curation write. No access to trips, reservations or profiles.

**Acceptance criteria**
- A non-curator gets 403 on every curation route (enumerated, as in QA authz).
- Re-checking a stale fact creates version n+1, supersedes version n, and makes it fresh. Verified without evidence is rejected; a licence that forbids storage is rejected.
- `content_sha256` is stored and returned in fact provenance.
- The queue lists the 4 access/safety facts as expiring 2026-10-19.
- Tests pass on SQLite and PostgreSQL (pgserver locally; CI once a remote exists). OpenAPI contracts are regenerated.

**Out of scope:** search prefilter (ticket T-CR005-S1, next), `/assist` (T-CR005-A1), any dashboard UI, any provider adapter.
