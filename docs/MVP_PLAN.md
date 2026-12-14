# AI Trip Companion — requirements digest and MVP plan

Prepared 2026-12-12 (America/New_York) for Ashwanth Kalyankumar. Written for the agent that will drive Claude Code on the Windows PC (§4 is the backlog).

**Basis.** Repo zip at HEAD of `main` (reported as `f28f42d`; the zip has no `.git`, so I could not confirm commit hashes or read git history). ChatGPT planning chat (32 user turns, Mar 18 – Oct 23 2026) used for intent only. The repo wins wherever they differ.
**What I ran myself** (Linux box, Python 3.13.5, Node 24.22.3, 2026-12-12): backend lint/types/tests/migrations/contracts, mobile lint/types/jest/bundles/doctor/audit, plus the GitHub Actions results for `f28f42d` read through the GitHub connector (read-only). **I did not run** emulators, a native build, a physical phone, or the Postgres test run. Anything resting only on repo docs is marked "docs only".

Contents: 1 Requirements digest · 2 Current state · 3 MVP definition and decisions · 4 Work packages · 5 Risks and open questions · Appendix A gate commands.

---

## 0. Headline findings (read first)

1. **CI exists on GitHub and is red.** The first run (push to `main`, sha `f28f42d`, created 2026-12-12 10:47 AM ET) finished with: backend **failure** (4 tests), backend-postgres **failure** (`alembic check`), dependency-audit **failure** (1 critical npm advisory), mobile **success**, EAS native builds skipped (manual-only job). Only one run is listed for the repo. The docs still say "CI has never run / no remote". See §2.4.
2. **Four to five backend tests are clock bombs.** Seeded place facts expire (7 days for access/safety, 30 days otherwise, from 2026-10-12), and tests hard-code 2026-10 dates while the server reads the real clock. In my full run 5 failed, 623 passed (628 total, matching the chat's count). The product behaviour (stale facts read as "unknown") is correct; the tests are wrong. One more test (`test_partial_routing_outage_flags_exactly_the_failed_legs`) failed in the full run but passed alone, so it may be order-dependent. Not diagnosed.
3. **The first real Postgres/PostGIS run has never happened.** CI stops at `alembic check` on the PostGIS image because the image's own tables (`spatial_ref_sys`, tiger-geocoder tables such as `loader_platform`, `state`, `zip_lookup` …) look like "drift". Pytest on Postgres never started. Expect more findings once it does (the docs say PostGIS and pg_trgm paths are unverified).
4. **The app is not yet destination-independent in the UI or in SOS**, even though the engine mostly is. Concretely: the only way to create a trip in the mobile app is a button that imports the Vegas fixture; the clock picker offers only three US zones; the trip screen says "Nevada / Utah / Arizona"; SOS is hard-coded to US 911; the server's legacy pilot routes and `FIXTURE_PATH` still point at `vegas_2026.json`. §4 WP-03 to WP-05 fix these.
5. **There is no way to run it for real away from the PC yet:** no production auth, no hosting, no HTTPS backend, no release-signed build, nothing run on a physical phone. A release build refuses plain http by design.
6. **Docs are stale in places:** README still says "M1 pending sign-off"; IMPLEMENTATION_STATUS quotes 505 backend tests and "CI never run"; the later offline/incident docs are accurate and newer. Trust the INCIDENT doc and the code over the status table.

---

## 1. Requirements digest

### 1.1 Product vision and users
- **Vision.** "A destination-independent AI trip companion that imports real trips, validates feasibility, adapts schedules, and narrates verified nearby points of interest" [PRD §Mission]. Chat tagline: *Plan my trip. Adapt to me. Help keep me safe.*
- **Primary user (chat, "Option A").** Families doing road trips (2–6 people), secondary couples, first-time US travelers, pet owners. This was the *original* wedge (US national parks/road trips); Ashwanth then said destinations beyond the US (the chat names Swiss, Thailand, Vietnam, Bali, Kenya; later India) come "region by region" on the same backend [chat U2, U15].
- **The one real user today** is Ashwanth, testing on his own trips. Pilot: Las Vegas–Utah–Arizona, Oct 21–27 2026 (now in the past, so it is a regression fixture, not a live trip).
- **Scope freeze (2026-10-12).** CR-003 to CR-007 plus M0–M4; no new features; one reusable global backend, region data added incrementally [PRD §Scope freeze; chat U15].
- **Platforms.** Android and iOS from day one [CLAUDE.md]. Reality: Android emulator-tested only.
- **How the team works.** ChatGPT = product brain and prompt writer; Claude Code in VS Code = developer, with agents architect / implementer / reviewer / qa-engineer / data-verifier / safety-privacy-reviewer [`.claude/agents`]; Ashwanth approves. Claude Code runs on his PC (Max plan, shared with other projects).

### 1.2 Functional requirements by area
Status key: **T** = covered by automated tests that pass (backend rows: my run, with the clock caveat in §0.2); **D** = implemented, evidence is docs/emulator only; **P** = partial; **—** = not implemented; **⚠** = implemented with a known defect.

**A. Import, provenance, immutability**
| ID | Requirement | Source | Status |
|---|---|---|---|
| A1 | Preserve the raw import byte-for-byte with SHA-256; version 1 derived deterministically; baseline immutable | PRD feat.1; ADR-1 §3; MILESTONES M1 | T (`test_api_m1`, `qa/test_qa_fixture_invariants`) |
| A2 | Every parsed item keeps a source pointer; unmapped input is preserved and reported, never guessed | `engine/normalize.py`; PRD feat.1 | T |
| A3 | Import *screenshots* or structured data | PRD feat.1 | **P**: structured JSON only (`POST /v1/trips/import`, schema `RawTrip` in `normalize.py`). No screenshot/PDF/text import. **No mobile UI to import anything but the Vegas fixture.** |
| A4 | Fixed-time strings parsed only in 24-hour "HH:MM text" form, optional "~"; anything else is stored with unknown time | `normalize.py FIXED_RE` | T, but a limitation for real itineraries ("9am", "9:00 AM" do not parse) |

**B. Validation (deterministic; the model never approves)**
| ID | Requirement | Source | Status |
|---|---|---|---|
| B1 | Detect weekday/date mismatch, timezone shifts, overlaps, missing arrival/check-in buffers; hard vs soft constraints; never auto-move hard constraints | PRD feat.2–3 | T |
| B2 | Times are ISO with IANA zone; DST gap/fold rejected; user must confirm each fixed time's clock; Arizona/Navajo advisory by zone behaviour | CLAUDE.md; ADR-1 §10 | T (advisory is US-specific but zone-gated, harmless elsewhere) |
| B3 | Unknown routing / buffers need acknowledgement (one tap per group), not silently pass | ADR-1 Consequences | T |
| B4 | Version statuses: Draft, Published – Unverified, Travel-Ready (unreachable until live-intel exists), Original import, Rejected, Superseded; validators decide, not a model | PRD §statuses | T |
| B5 | Profile conflicts (pets, mobility) flagged only where a verified source exists | PRD; PRIVACY | T |

**C. Editing, proposals, approval**
| ID | Requirement | Source | Status |
|---|---|---|---|
| C1 | One closed edit-op schema (add/remove/move/reorder stop, resolve_place) shared by manual edits, rule parser and any model; models cannot set times/zones/notes or link places | ADR-1 §6; ARCH §Intelligence boundary | T |
| C2 | Before/after human-readable diff; explicit approval with revision + content hash; idempotency keys; optimistic concurrency | PRD feat.6; ADR-1 §5,§9 | T |
| C3 | Conversational change requests via rule parser or AI proposer, behind consent | PRD M1; chat U8 | P: AI proposer is a deterministic **mock** that rewrites phrasing into rule-parser commands. No real LLM. |
| C4 | App *suggests a plan from inputs* (dates, group) if the user permits, then user tweaks it | chat U8; CLAUDE_CODE_IMPLEMENTATION_PROMPT | **—** (no generation endpoint; only edits to an imported plan) |
| C5 | Unified "assist" box: change request or place search, never auto-applied | DESIGN-S §3 | P: `POST /trips/{id}/assist` exists (backend, tested); **no mobile UI**; the "question about a place" branch is not implemented |

**D. Travelers, consent, privacy**
| ID | Requirement | Source | Status |
|---|---|---|---|
| D1 | Traveler profiles (age, pet, mobility, allergies, diet, pace) with hard delete | PRD; MILESTONES | T + docs-only emulator |
| D2 | Granular, revocable AI consent bound to exact text hash and policy version; ages/allergies/diet never sent to a model; a third-party provider needs a new consent text naming it | PRIVACY §AI; ADR-1 §7 | T |
| D3 | Delete trip, delete account (`DELETE /v1/me`), export | PRD feat.9; PRIVACY | Delete: T. **Export: —** (PRD says "delete/export") |
| D4 | Retention: proposal text redacted at 30 days, idempotency 24 h, audit 400 days; purge job | PRIVACY | Job exists (`scripts/purge_expired.py`); **not scheduled** |
| D5 | Least privilege, secrets server-side, no location collected until opt-in | CLAUDE.md; PRD feat.9 | T (no location code exists) |

**E. Place registry and knowledge (CR-005)** — T for all (hundreds of tests in `tests/test_places*.py`, `tests/test_search.py`, `tests/test_curation.py`, `tests/qa/*places*`). Includes: 24 place types, aliases, provider ids, relationships, versioned facts with claim status/freshness/licence, accommodations, private reservation matching (masked confirmations), enrichment adapter interface (**no provider connected**), place events, narration script structure, trips link to places only by manual `resolve_place` [PRD §CR-005; ADR-2]. Pilot catalog = 28 US places, 27 relationships, 8 facts, fetched 2026-10-12, **now all stale** (served as unknown). Known limits: matching loads the whole catalog per request unless using the trigram table; `normalize_name` strips Devanagari vowel signs [DESIGN-S §1] (matters for India).

**F. Curation and search**
| ID | Requirement | Source | Status |
|---|---|---|---|
| F1 | Search places/aliases/landmarks/accommodations with spelling tolerance, ranking, disambiguation; hotels/airports never auto-selected | DESIGN-S §1; IMPL Workstream C | T (SQLite). pg_trgm/PostGIS: **unverified** (portable trigram table used instead) |
| F2 | Curation API: sources with content hashes, licence-gated snapshots, fact proposals, four-eyes approval, audit | CURATION.md | T, but 3 of the 4 CI failures are in this area (clock) |
| F3 | Create places/aliases/relationships, merge, candidate promotion, curator UI | DESIGN-S §2 | **—** (code/fixture only) |

**G. Offline trip package (itinerary, places, bookings; maps and audio explicitly not included)** [OFFLINE_PACKAGE; INC]
Encrypted per-trip SQLite copy, user-initiated download, resumable, atomic activation, SHA-256 per part, storage check, retention 30 days after trip, crypto-shredding on removal, "not live" banners, SOS inside the copy. Status: T (jest 124, backend `test_offline_package.py`) + emulator evidence (docs only; one emulator fully accepted after the 2026-10-22 incident, two partially). **⚠** API client has no request timeout (137 s spinner measured before "Open offline copy" is offered). **Not tested on a physical phone.** Maps and audio: **—** (blocked on licence/provider/approved narration).

**H. SOS and safety**
SOS button on every screen opens the phone dialer for 911 only after confirmation; never auto-calls/texts; no location [PRD; CLAUDE.md; PHONE_PILOT]. Status: D (emulator: dialer pre-filled, call never placed). **⚠ US-only, number hard-coded in `app/sos.tsx`; "should vary by country" was the user's own requirement [chat U8].** Never encourage phone use while driving; audio-first, passenger-friendly [CLAUDE.md] — no audio exists yet.

**I. Live Travel Intelligence (CR-003)** — contracts only (`live_intel/contracts.py`, schemas exported). `NullRoutingProvider`: every travel time is "unknown". No weather, closures, roads, permits, hours, alerts, or alert delivery. Deferred by PRD until provider selection and licensing.

**J. M3 features (GPS proximity, debounced audio narration, grounded chat, maps)** — **not started**; no location, notification, audio or map package in `package.json`. CLAUDE.md requires development builds and physical-device tests for these.

**K. CR-004 booking intelligence, CR-006 dashboard/memories/expenses, CR-007 billing** — CR-006: only `GET /v1/me/dashboard` (groups trips by phase using the server date). CR-004: only private reservation matching. CR-007: design only. Everything else **—** (M5/M6).

**L. Platform, delivery**
Expo SDK 54 / RN 0.81.5, expo-router, EAS profiles (development, development-simulator, preview, production); real bundle ids not chosen (`com.example.aitripcompanion`); production auth not implemented (`AUTH_MODE` other than `dev` raises); no Dockerfile or deployment config in the repo; contracts exported (`packages/contracts`) with a drift check.

### 1.3 Non-functional, safety and privacy rules (from CLAUDE.md, PRD, PRIVACY)
1. Never fabricate a POI, hours, permit, trail access, weather, drive time, safety status, booking or GPS location. Unknown means unknown. A failed lookup is never replaced by generated facts.
2. Every external fact has source, `checked_at`, timezone, confidence, expiry; user-provided never counts as verified; freshness windows (route 24 h, road 12 h, closure 24 h, weather 48 h, hours 7 d, permit 30 d, suitability 90 d).
3. An LLM may propose; deterministic validators gate publishing. Never auto-change confirmed bookings; fixed times are immutable through edits.
4. Route times only from a licensed routing provider; unknown when offline.
5. API keys (model, routing) live server-side only; bundle secret scan in CI.
6. No location until explicit permission; delete/export; minimal retention. No automatic voice interruptions while driving.
7. No real emergency calls or messages in tests; SOS is user-initiated through the native dialer; no claim of 911 dispatch or text-to-911 coverage.
8. Never use `--no-verify`, silently skip tests, or claim success without command output. Android **and** iOS must compile before a milestone is "complete" (iOS never has).
9. Simulation is not evidence of device behaviour: GPS, background location, audio focus, notifications, Keystore hardware, TalkBack, touch targets need a physical device.
10. Accessibility: large controls, TalkBack labels, 48 px targets (manual check pending).

---

## 2. Current state

### 2.1 What exists (verified by listing and reading the repo)
- **Backend** `services/api` (FastAPI 0.143, SQLAlchemy 2.1, Alembic): 5 migrations (0001–0005); `app/engine` (content, ops, validators, diff, timezones, normalize); `app/proposers` (rule parser, mock AI); `app/places` (registry, search, matching, curation, enrichment interface, seed); `app/live_intel` (contracts); `app/offline_package.py`; ≈60 REST routes under `/v1` (trips, versions, ops, proposals, publish, travelers, consents, bookings timezone, places, reservations, curation, assist, dashboard, offline package) plus legacy `/v1/trips/pilot*` and `/health`. Scripts: seed, reindex, purge, grant_role, export_contracts, demo_e2e.
- **Mobile** `apps/mobile` (Expo router): trip list, trip overview, draft editor (change request preview/apply, up/down/remove/add stop, clock confirmation, diff, checks, approval), travelers, AI permissions, history, original import, place search, offline copy, SOS. Offline crypto/SQLite store. e2e drivers in `e2e/*.py` (emulator only).
- **Other:** `fixtures/vegas_2026.json` (byte-exact), `fixtures/places/pilot_catalog.v1.json`, `packages/contracts`, `docs/` (listed in task), `.claude/agents` (6 agents), `.github/workflows/ci.yml`, `docker-compose.yml` (Postgres/PostGIS only; no API image).
- **Not present anywhere:** map SDK, location/notification/audio packages, real LLM client, routing/weather/alert provider, auth, Dockerfile/deploy config, iOS project (`ios/` is git-ignored and never generated), release signing, analytics.

### 2.2 Evidence I produced (2026-12-12)
| Check | Result |
|---|---|
| `ruff check .` / `ruff format --check .` | pass / 65 files formatted |
| `mypy app` (strict) | pass, 33 files |
| `python -m pytest` (SQLite) | **623 passed, 5 failed** (628). Failures: `test_curation.py::test_recheck_of_stale_fact_creates_next_version_after_explicit_approval`, `::test_conflicting_source_requires_acknowledgement_and_is_shown_as_conflicting`, `::test_same_document_value_change_requires_acknowledgement`, `test_places.py::test_place_detail_exposes_provenance`, `qa/test_qa_unknowns_routing.py::test_partial_routing_outage_flags_exactly_the_failed_legs` (this last one passes alone). First four are the clock bombs (seeded facts expired; "unknown" returned instead of "known"/"conflicting"). |
| `pytest ../../tests` | 3 passed |
| `alembic upgrade head` / `alembic check` (SQLite) | upgrade 0001→0005 OK; "No new upgrade operations detected" |
| `export_contracts.py --check` | contracts up to date |
| mobile `npm ci`, `lint`, `typecheck` | pass |
| `jest --ci` | **124 passed**, 10 suites |
| `expo-doctor` | 18/18 |
| `bundle:check` (Android + iOS Hermes) | both built (JS only, **not** native builds) |
| `npm audit` | **53 vulnerabilities: 46 moderate, 6 high, 1 critical** (critical = `cross-spawn` 7.0.0–7.1.0 range, three Windows-only command/argument-injection advisories; installed 7.0.6 via eslint, jest/execa and @expo/cli; npm offers a non-breaking `npm audit fix`). Docs said 0 critical. |
| `decode-uri-component` | resolves to the vendored `0.5.0-cjs.1` |

### 2.3 Per milestone / change request: implemented vs verified vs claimed
| Item | Implemented | Verified (how) | Claimed but unverified |
|---|---|---|---|
| M0 monorepo, contracts, CI | yes | contracts drift check passes; CI file runs (but red) | "Both platform builds": **no** iOS ever; Android debug/test builds only on his PC (docs) |
| M1 planning (import, profiles, consent, proposals, versions, diffs, validation, approval) | yes | 600+ backend tests, jest | "Reviewed, no critical/high findings" (docs; I did not re-review). Human sign-off: "conditional" 2026-10-21, not production or physical devices |
| CR-003 | contracts only | schema tests | any live behaviour: none exists |
| CR-005 registry | yes | tests; Postgres 16.2 run reported in docs (509 passed) | PostGIS/pg_trgm, concurrency: never run. Pilot catalog quotes cannot be re-proven (no snapshots stored) and are now stale |
| CR-005 ext. curation C1, search S1, assist | yes (assist has no UI) | tests (SQLite) | Postgres search path; 1M-row performance target never measured |
| CR-006 | dashboard endpoint only | test | everything else deferred (M5) |
| CR-007 / CR-004 | design / matching only | — | — |
| Offline package | yes | jest + backend tests; emulator runs (docs): Pixel_9 fully accepted on release-variant build without Metro; other two emulators partial (emulator Wi-Fi/cellular flapping) | physical phone, iOS, real Keystore hardware, TalkBack, update-with-copy on a real device |
| Android build | debug + test-release APK built on his PC (docs) | not reproducible by me | no signed release build; no iOS |
| Emulator smoke (phase 0) | 8/8 on 3 emulators (docs) | screenshots in `docs/acceptance/android/` | physical phone |
| Offline-fix commits `9dd0b93`, `38fe686`, `f28f42d` | code for the `sqliteStore` queue, single-SELECT read, `usePushOnce` and release acceptance driver is present in the zip | read the code (`sqliteStore.ts` has the operation queue; `readActive` is a single LEFT JOIN) and jest regression tests pass | the release-APK acceptance steps 11–12 and the other two emulators (INCIDENT doc itself says so) |

### 2.4 GitHub Actions on `f28f42d` (read via GitHub connector)
| Job | Result | Cause |
|---|---|---|
| backend (lint, types, tests, migrations, contracts) | **fail** at `pytest` | 4 failed / 624 passed, same clock-bomb tests as above |
| backend on PostgreSQL/PostGIS | **fail** at `alembic check` | "New upgrade operations detected: remove_table …" for ~37 PostGIS/tiger tables (`spatial_ref_sys`, `loader_platform`, `zip_lookup`, `edges`, …); Alembic needs an `include_object` filter. `pytest` on Postgres never ran |
| mobile | **pass** | lint, types, jest, expo-doctor, bundles, secret scan, decode-uri guard all pass on Node 22 / npm 10 (the doc's worry about npm 10 is resolved) |
| dependency audit | **fail** at `npm audit --audit-level=critical` | 1 critical (`cross-spawn`), 53 total |
| EAS native builds | skipped | `workflow_dispatch` only; needs `EXPO_TOKEN` |
Also: `pip-audit` passed in that job (the failure is in the later npm step). Only one workflow run exists; pushes to `feat/**` did not produce a second run in the list.

---

## 3. Proposed MVP

### 3.1 Definition
> **MVP = Ashwanth can, on his own Android phone, create or import a real trip for a destination that is not Las Vegas (first target: the India itinerary he will supply), review and edit it, approve it with honest "unknown" labels, download an encrypted offline copy, read it in a no-signal area after the app has been force-closed, and reach the right local emergency dialer. Backed by a hosted HTTPS backend with real login. CI green on GitHub. Verified on a physical phone.**

Why this and not more: it is the smallest slice that (a) removes every hard dependency on the Vegas pilot, (b) works away from his PC, and (c) respects the "unknown, never guessed" rules without needing any licensed data provider. Every feature that needs a provider decision, a licence, or device-only verification is out until after he has used the MVP once on a real trip.

### 3.2 In scope
| # | Capability | Why in |
|---|---|---|
| 1 | CI green on GitHub (backend, Postgres/PostGIS, mobile, audit) | Required by CLAUDE.md "tests pass in CI"; today it is red |
| 2 | Destination-independent trip creation in the app (form + paste of the existing JSON shape), any IANA zone, optional destination country, no Vegas strings in UI | Without this he cannot enter the India trip |
| 3 | Country-aware SOS (dialer number from a **sourced** per-country record, travelling inside the offline copy); "unknown, call local emergency number" when no record | His own requirement; US-only today; safety-critical |
| 4 | Edit/approve/diff/version flow (already built), Published – Unverified labelling kept | Core value, already tested |
| 5 | Offline copy (already built) + request-timeout fix | Core to his stated need (no coverage on road trips) |
| 6 | Production authentication, hosted HTTPS backend, scheduled retention job | Needed for a release build to talk to anything; privacy rules |
| 7 | Signed Android release build with embedded JS, real application id | Installable without Metro or his PC |
| 8 | Physical-phone acceptance run with evidence | Only physical evidence counts for offline/Keystore/SOS/TalkBack |
| 9 (optional, needs OK) | "Open in Maps" hand-off (user taps; app does not show times) | Gives navigation without choosing a routing licence; see D8 |

### 3.3 Out of scope for MVP (and why)
| Out | Why |
|---|---|
| Live travel times, weather, closures, road/permit alerts (CR-003 integrations) | Need provider selection, licensing and cost decisions; PRD defers; travel times stay **unknown** and acknowledged. Travel-Ready therefore stays unreachable |
| Offline maps, audio narration, GPS proximity, geofences, driving-safe audio (M3) | Need licensed map/TTS provider, approved narration, development-build native modules and physical GPS/audio-focus tests |
| Real LLM proposer; AI "generate a plan from my inputs" | Not needed to use an imported plan; needs provider + consent text + cost decision. First thing after MVP (P1) |
| Screenshot/PDF/free-text import | Needs LLM or OCR; form + structured paste covers the MVP |
| India place catalog, India emergency/travel data beyond the single emergency record | Data must be sourced; trip stops stay "unresolved" (non-blocking info issue) until curated |
| iOS | No Apple account, no Mac/EAS; CLAUDE.md wants iOS compile evidence eventually, but it cannot be done without Ashwanth (D5). JS bundles for iOS keep being built in CI so code does not drift |
| CR-006 memories/expenses, CR-007 billing, CR-004 recommendations | Scope-frozen later milestones (M5/M6) |
| Expo SDK upgrade (54→57) | Not needed for an installable APK; the docs' own plan says it does **not** fix the one shipped advisory. Revisit before M3 |
| Curator UI, place-creation API, export-my-data | Deferred in docs; export is flagged as a gap in PRD feat.9 (add to post-MVP, or decide it is required before anyone but Ashwanth uses it, see D11) |

### 3.4 Decisions only Ashwanth can make
| ID | Decision | Options named in the repo docs | Blocks |
|---|---|---|---|
| D1 | **Where the backend runs** (and who pays) | PHONE_PILOT lists: a managed host with managed PostgreSQL (examples named there: Fly.io, Render, Azure App Service); his own server with TLS; or a private overlay network (Tailscale with `tailscale serve` HTTPS on his PC), which is personal-only and needs his explicit approval | WP-08, WP-09 |
| D2 | **Authentication** | Docs say "real auth (OIDC)". For a one-person MVP a simpler server-verified credential is possible; for anyone else, an auth provider. I do not recommend a vendor; the choice affects cost, privacy review and the mobile sign-in flow | WP-07 |
| D3 | Database in production | PostgreSQL (the documented target; SQLite is test/dev only) | WP-08 |
| D4 | App identity: application id / bundle id and app name; sideload APK vs Play Store; who holds the signing keystore (never committed) | placeholder is `com.example.aitripcompanion` | WP-09 |
| D5 | iOS in MVP or not (needs Apple Developer account and EAS or a Mac) | docs: "iOS needs macOS or EAS" | optional WP |
| D6 | The India itinerary and what "India" means for the first target (cities, language(s), the timezone is a single IANA zone but confirm), plus which emergency-number source he trusts | — | WP-04/05 acceptance |
| D7 | Accept that MVP plans publish as **Published – Unverified** with many "unknown travel time" acknowledgements (per day group) | ADR-1 | MVP definition |
| D8 | Allow an "Open in Maps" hand-off button (user-initiated; passenger use; app shows no travel time) given the "never encourage phone interaction while driving" rule | — | WP-11 |
| D9 | LLM provider, monthly budget cap, and willingness to re-consent users (new consent text naming the provider) | PRIVACY §AI processing | post-MVP P1 |
| D10 | Routing/weather/alert providers and licences (CR-003) | provider-adapter-proposal: Wikidata first (CC0) for identity, NPS only after written licence review (no terms found) | post-MVP |
| D11 | Is account/trip **export** required before sharing the app with anyone besides himself? Is a privacy/legal review needed (docs: "not a legal review") before others use it? | PRIVACY | any non-personal use |
| D12 | Formal M1 sign-off (currently "conditional") | IMPL §Controlled sprint | MVP sign-off record |
| D13 | Claude Code budget: the Max plan is shared across ~6 bots; accept the pace of one WP per session, run serially | — | schedule |

---

## 4. Work packages (ordered, each one Claude Code session)

**How to run each one.** Branch from `main` as `wp/NN-short-name` in `C:\co-pilot\trip`; one PR per WP. Copy this file into the repo as `docs/MVP_PLAN.md` first (it lives at `/workspace/trip/MVP_PLAN.md` on the planning box). Start every session with: "Read CLAUDE.md and docs/MVP_PLAN.md §4 WP-NN. Invoke architect for a short plan, implementer to code with tests, reviewer and qa-engineer to check independently (safety-privacy-reviewer for WP-05/07). Report exact commands and output." Do not push to `main`; push the branch and open a PR so CI runs. Pushing and opening PRs are actions Ashwanth must approve each time (or grant a standing rule).
**Gates** are defined in Appendix A: **B** backend, **M** mobile, **PG** Postgres run, **CI** = the PR's GitHub Actions run is green.
Sizes: S ≈ one short session, M ≈ one normal session, L ≈ near a full session (split if it overruns).

### WP-01 — Backend CI green (S/M)  *no decisions needed*
**Why.** §0.1–0.3. **Do:** (1) make the 4–5 clock-bomb tests time-independent: inject or freeze the clock in the test harness (the server stamps freshness from the real clock; tests hard-code 2026-10 dates) without changing product behaviour; stale facts must still read as unknown. (2) Diagnose the order-dependent `test_partial_routing_outage_flags_exactly_the_failed_legs` (passes alone, fails in the full run). (3) Add an Alembic `include_object` filter so PostGIS/tiger tables and `spatial_ref_sys` are ignored by `alembic check` on Postgres. (4) Get `pytest` running on Postgres for the first time; record and fix or ticket every Postgres-only failure honestly (do not skip tests). (5) Record whether `pg_trgm` is present on the CI image and what the capabilities probe reports.
**Accept:**
- Gate B passes locally on real today's date **and** with the clock faked to two other dates (one before 2026-10-19 and one in 2027); state the method used.
- Gate PG passes locally if Docker/Postgres is available, otherwise CI is the proof.
- CI jobs "backend" and "backend on PostgreSQL/PostGIS" are green on the PR.
- No test is deleted, skipped or xfailed to get there; any new skip is listed with a reason in the PR.
**Commands:** Gate B; Gate PG; run the full suite twice in a row, and run the flaky test alone and inside the full run, to prove the ordering issue is gone.

### WP-02 — Mobile/audit CI green + doc truth sync (S)  *no decisions needed*
**Do:** (1) resolve the critical npm advisory with the non-breaking `npm audit fix` path; re-run Gate M fully (the vendored decode-uri-component override and its CI guard must still hold; revert anything `expo install --check` flags); update `SECURITY_DEPENDENCIES.md` with the new counts and the 2026-12-12 date. Keep CI policy "fail on critical" as is. (2) Correct stale docs: README status line, IMPLEMENTATION_STATUS (test counts, "CI never run / no remote"), RUN_WINDOWS notes if touched. Link this plan from README.
**Accept:** Gate M passes; `npm audit --audit-level=critical` exits 0; CI jobs mobile + dependency-audit green on the PR; docs state what CI actually shows, with the run URL.
**Commands:** Gate M; `npm audit --audit-level=critical`; `npm ls decode-uri-component --all --parseable --long` (must show only `0.5.0-cjs.1`).

### WP-03 — Destination independence audit and refactor (M)  *no decisions needed*
**Do:** (1) Replace Vegas/US hard-coding: `TripOverviewScreen` subtitle ("Nevada / Utah / Arizona"), `PlaceSearchScreen` placeholder, `DraftScreen` example text, `format.ts` `ZONE_CHOICES` (US-only). New clock picker: any valid IANA zone, with a short common list and a search field; show the zone's current UTC offset and whether it observes DST **computed from tzdata, not hard-coded text**. (2) Quarantine the pilot: `POST /v1/trips/import-pilot-fixture`, legacy `/v1/trips/pilot*` routes, `FIXTURE_PATH` and the "Import pilot itinerary" button only in development/test builds; keep the Vegas fixture as a regression test. (3) Add a **synthetic** non-US fixture (clearly labelled synthetic; no real operator or confirmation data) covering a no-DST zone (e.g. Asia/Kolkata) and a DST zone with a mid-trip change, non-ASCII place names (include a Devanagari name), and times near midnight; add backend and jest tests for import → validate → draft → approve → offline package. (4) Fix or document-with-test the Devanagari matra stripping in `normalize_name` noted in DESIGN-S. (5) Keep the Arizona advisory (zone-gated) and confirm it does not fire for the non-US zones.
**Accept:**
- `grep -rniE "vegas|nevada|utah|arizona|zion|bryce|antelope" apps/mobile/src apps/mobile/app services/api/app` returns only comments, the quarantined dev-only code, and the Arizona/Navajo timezone logic (list each remaining hit with justification in the PR).
- New synthetic-fixture tests pass; existing Vegas fixture tests still pass byte-for-byte (`tests/test_fixture.py`, `qa/test_qa_fixture_invariants`).
- Release-variant check: the pilot-import button is absent in a non-development variant (jest test on `APP_VARIANT`).
- Gates B and M pass; CI green.

### WP-04 — In-app trip creation and robust import (M/L)  *needs D6 only for the final acceptance*
**Do:** (1) Mobile "New trip" screen: title, start/end date, destination country (optional ISO 3166-1 alpha-2, user-chosen), generated day rows; per day: place list, overnight (free text), fixed times (24-hour time picker + label + optional "approximate"). It builds the **existing** import JSON (`RawTrip` shape) and posts it to `POST /v1/trips/import`, so raw-import preservation and the normalizer stay the single path. (2) A second path: "Paste trip JSON" with schema errors shown in plain language (the server already returns `IMPORT_SCHEMA_INVALID` with details). (3) Extend the fixed-time parser to accept "9:00 AM" / "9am" / "21:30" forms **deterministically** and keep unparseable text visible as "time unknown" (never guessed); add tests. (4) Add optional `destination_country` on `Trip` (next free migration, 0008 after WP-PROVIDERS-INTEGRATION; regenerated contracts, offline manifest field) — needed by WP-05. (5) After create, route the user straight to the clock-confirmation and checks flow; make the "how many acknowledgements" burden visible and group them (reuse the per-group ack UI).
**Accept:**
- Gate B, Gate M, contracts drift check pass; `alembic upgrade head && alembic check && alembic downgrade base` on SQLite **and** Postgres.
- Jest: creating a 3-day synthetic trip yields the same JSON the API stores byte-for-byte (`GET .../raw-imports` hash equals the client's payload hash).
- Backend tests: 12-hour and 24-hour time forms parse; garbage stays "unknown"; a hard-booking can still not be modified through edit ops.
- Emulator or device (docs-only unless Ashwanth runs it): create trip → confirm clocks → publish as Published – Unverified → download offline copy.
- **When D6 arrives:** the India itinerary is run through this flow as the acceptance case; the raw text he supplied is preserved; every unmapped part is reported, not dropped.

### WP-05 — Country-aware SOS and emergency data, including offline (M)  *needs a sourced emergency-number record; safety-privacy-reviewer mandatory*
**Do:** (1) Data model/record for per-country emergency info following the repo's fact rules: country code, number(s), what each reaches, **source URL, checked_at, expiry, verification status**, and "unknown" as a first-class state (no record ⇒ show "Emergency number for this country is not recorded; dial your local emergency number" and offer **no** pre-filled number). (2) US record keeps 911 and the existing "text-to-911 availability varies" text. (3) For India (or any new country) the record must be created **only** from an official source fetched in the session with the retrieval stored; I (the planner) have not verified any number and the docs do not contain one. Ashwanth confirms the source (D6). (4) `GET /v1/emergency/{country}` (replace the US-only legacy route), the trip's `destination_country` selects the record; SOS from the trip list with no trip shows an explicit country chooser, not a default. (5) The record is included in the offline package (new part or manifest field; bump the package format version, with a golden-hash test) so SOS shows the right number with no signal. (6) Keep: dialer opens only after confirmation, never auto-calls/texts, no location collected.
**Accept:**
- Backend tests: record freshness rules; unknown country ⇒ no number; stale record ⇒ shown with "re-check" warning rather than silently trusted (decide with the reviewer and document).
- Jest: SOS text and `tel:` target derive from the record; no hard-coded "911"/"USA" left in `sos.tsx`; offline copy shows the stored record with airplane mode (existing offline test harness).
- Safety-privacy-reviewer report attached; **no real call or message** in any test (existing telecom-record check on emulator stays).
- Gates B and M pass; offline package golden/format tests updated; CI green.

### WP-06 — Client resilience: request timeouts and offline-first affordance (S)  *no decisions needed*
**Do:** add a bounded timeout to the API client (AbortController) with a distinct "timed out" error; on any trip screen, offer "Open offline copy" immediately when the server request is slow or failed (do not wait for the OS-level ~137 s); apply the existing double-tap guard to other navigation buttons; add a timeout around the offline store queue so one stuck native call cannot block reads for the whole session (INCIDENT "Remaining risks").
**Accept:** jest tests with fake timers for timeout, fallback and the stuck-queue case; Gate M passes; on emulator with the API black-holed, the offline copy is offered within the chosen timeout (docs-only evidence unless run).

### WP-07a/b — Production authentication (L, split) *blocked on D2*
**07a backend:** implement `AUTH_MODE` for the chosen scheme: server-side verification, maps verified identity to the existing `user id`; `X-Dev-User` refused outside dev/test (existing fail-closed test stays); curation roles remain operator-only (`grant_role.py`); no secrets in the client; rate limiting/lockout appropriate to the scheme. **07b mobile:** sign-in/out screens, token in `expo-secure-store`, the client sends credentials, release variant never sends `X-Dev-User`, sign-out and "delete all my data" wipe offline copies/keys; tie offline copies to the signed-in account (known limit in OFFLINE_PACKAGE).
**Accept:** the whole QA authz suite (`test_qa_authz.py`) passes unchanged in intent under the new mode (other user's trip ⇒ 404); new tests for expired/forged/missing credentials; Gate B, M, PG; safety-privacy-reviewer pass; no credential in the bundle (CI secret scan + a new grep); CI green.

### WP-08 — Deployment artifacts and staging deploy (M; deploy step is human-gated) *blocked on D1, D3*
**Do:** API Dockerfile and a production compose/IaC file for the chosen host; env-driven config (`APP_ENV=production`, `DATABASE_URL`, auth settings, AI off); run `alembic upgrade head` on release; health/readiness; structured logs without request bodies or PII; scheduled `purge_expired.py` (daily, PRIVACY §Retention); backup/restore note; `docs/DEPLOY.md`. Seed data not required in production unless chosen. **The actual deploy, account creation, spending and DNS/TLS are Ashwanth's approvals; Claude Code must stop before them.**
**Accept:** image builds locally; container starts against Postgres, migrations apply, `/health` answers, `/docs` is **not** exposed (it is dev-only today), dev auth refuses to start (existing test); an HTTPS `curl` of `/health` and an unauthenticated `GET /v1/trips` ⇒ 401 against staging; retention job run once with logged output; CI green.

### WP-09 — Signed Android release build (M) *blocked on D4, WP-07, WP-08*
**Do:** real application id/name; `EXPO_PUBLIC_API_URL` is baked at build time, so document the rebuild-on-server-change consequence; release build with embedded JS (via `eas build` with Ashwanth's Expo account, or a local Gradle release signed with a keystore he keeps outside the repo); confirm the release variant refuses plain http (`apiConfigError`) and that the test-only cleartext plugin (`TRIP_LOCAL_TEST_BUILD`) is **not** applied to this build; set `allowBackup=false` retained; produce APK/AAB plus checksum; document install.
**Accept:** artefact exists and installs on an emulator via `adb install`; app launches against staging over HTTPS with real login; bundle secret scan clean; `bundle:check` and Gate M pass; CI green. EAS needs `EXPO_TOKEN` (his decision to add it as a repository secret); if absent the step is reported **blocked**, never passed.

### WP-10 — Physical-phone acceptance and MVP sign-off (M, human in the loop)
**Do:** Claude Code prepares a one-page checklist and an evidence template from PHONE_PILOT §1 tests plus the new ones; Ashwanth runs them on his phone and sends screenshots/notes. Checklist: install; sign in; create the India (or synthetic) trip; confirm clocks; publish as Published – Unverified; download offline copy; airplane mode + force-close + cold start (no Metro, no PC) + read all days, places, bookings; SOS shows the right number and opens the dialer **without calling**; refresh; remove copy; delete all my data; TalkBack pass on trip list/overview/draft/SOS; touch-target check; battery note; app update keeps the offline copy.
**Accept:** every checklist row has a physical-device result (pass/fail/blocked) with evidence in `docs/acceptance/android/phone/`; defects become new WPs; **no emulator result is counted**; Ashwanth signs the MVP (D12). Update IMPLEMENTATION_STATUS with only what was verified.

### WP-11 (optional, if D8 = yes) — "Open in Maps" hand-off (S)
**Do:** per stop, a button that opens the phone's maps app with the stop's name as a search query (user-initiated). Label: "Opens your maps app. This app has not verified the place, route or travel time." No coordinates, no ETA, no routing claim. There is no driving detection in the MVP, so the screen shows a "passengers only; never use the phone while driving" notice next to the button.
**Accept:** jest for the URL built (properly encoded, only whitelisted schemes); no place identity is implied; reviewer + safety-privacy-reviewer pass.

### After MVP (not scheduled; order proposed)
P1 Real LLM proposer behind `ModelClient` (needs D9; new consent text and policy version; golden tests with recorded output and no network; adversarial op tests) → then free-text/screenshot import and "suggest a plan from my inputs" (design needed). P2 India data readiness: Wikidata adapter per DESIGN-P (CC0, candidates only, never auto-merge), curation of sourced facts, place-creation API, Devanagari search recall. P3 M2: licensed routing provider (D10), buffer computation, booking-change workflow. P4 iOS build (D5) and iOS backup exclusion. P5 M3: location, audio, maps — development builds and physical-device tests. P6 Expo SDK upgrade per the existing plan. P7 export-my-data, then M5/M6.

---

## 5. Risks and open questions

### 5.1 Risks
| # | Risk | Impact | Mitigation |
|---|---|---|---|
| R1 | Fixed-date tests will keep rotting as real time passes | CI red again | WP-01 injects a clock; add a CI check that runs the suite under a faked future date |
| R2 | First Postgres/PostGIS run may expose real bugs (never exercised: row locks, JSONB, pg_trgm/PostGIS paths) | Schedule | WP-01 does it first; docs' Postgres 16.2 local run lacked both extensions |
| R3 | A new destination exposes untested assumptions beyond UI strings: 24-hour-only time parsing, US-only zone picker, Devanagari normalization, "Las Vegas airport" style ambiguity | Wrong or unusable import | WP-03/04 with a synthetic non-US fixture; run the real India itinerary as acceptance |
| R4 | Acknowledgement burden: every travel-time group and booking buffer needs a tap before publishing (the pilot showed 74 unverified items) | Poor UX on a long India trip | Keep honest labels (D7); group acks; consider UX tuning after the first real use; do not weaken validators |
| R5 | SOS with a wrong or unsourced number is a safety failure | Safety | WP-05 sourced record, "unknown" state, reviewer sign-off; never present an unsourced number as verified |
| R6 | Emulator evidence overstated before (INCIDENT doc); tests that never open the user's real path | False confidence | WP-10 requires physical-device evidence; add user-journey tests, not only happy paths |
| R7 | Auth + hosting add real attack surface and cost; privacy review "not a legal review" | Privacy/cost | D1/D2/D11; keep data minimal; no analytics; retention job scheduled |
| R8 | `EXPO_PUBLIC_API_URL` is compile-time; a server move needs a rebuild | Ops | Document; consider a configurable endpoint later |
| R9 | Offline copy is device-only and encrypted with a Keystore key: backup/restore or device change leaves it "damaged" (by design) | UX | Documented; refresh replaces |
| R10 | No iOS compile evidence at all; CLAUDE.md says a milestone is not complete without it | Policy | Report iOS as **blocked** in the MVP record unless D5 enables it |
| R11 | Seeded US catalog facts are stale and cannot be re-proven (no snapshots) | Misleading if shown as current | They already render as unknown; do not re-seed without sources |
| R12 | Claude Code Max usage shared by ~6 bots on one PC | Throughput, file/port collisions | Serial WPs; own branch; unique ports/AVDs; no parallel emulator runs |
| R13 | npm advisories keep appearing (46 moderate, 6 high remain) | Gate noise | Policy stays "fail on critical, track high"; revisit with SDK upgrade |
| R14 | Validators/dashboard use the server's current date; behaviour for trips entirely in the past is untested by me | Odd UX for old trips | Add a past-trip test in WP-03 |

### 5.2 Ambiguities and open questions in the docs
1. **Is M1 signed off?** README: "pending human sign-off"; IMPLEMENTATION_STATUS: "conditionally signed off 2026-10-21, not for production or physical devices". Treat as conditional until D12.
2. **Python version:** docs say 3.11 (CI uses 3.11); PRD/NEXT_STEPS say "3.12+". I ran 3.13.5; code passes except the date issue. Pick one and pin it.
3. **MILESTONES vs PRD:** M2–M4 content differs slightly in the two files (PRD M3 includes "CR-003 integrations", MILESTONES M3 says "first CR-003 integrations"); no effect on the MVP.
4. **Export:** PRD feat.9 says "delete/export"; only delete exists.
5. **"Screenshots" import** is named in PRD feat.1 but the repo only has structured JSON; unclear whether screenshots were ever meant for MVP. I treated them as post-MVP.
6. **Emergency number for any non-US country is not in the repo** and I have not verified one. Source required (WP-05).
7. **Whether the pilot Vegas data should remain in the production database** (it contains the original user itinerary and hotel-related notes); suggest not seeding production with it.
8. The chat shows ChatGPT telling Ashwanth the offline fix was uncommitted; the repo now has later commits. I could not read git history, so the hashes in the brief are unconfirmed here.
9. CI only produced one run; I do not know whether pushes to `feat/m0-m1` were expected to trigger it (the trigger list includes `feat/**`).
10. Items in the chat but not in the repo scope: "audio-first" driving guide, live notifications/updates (U11), booking-site account linking (U13: booking.com, trip.com etc.), payments. Treated as later milestones per the scope freeze.

---

## Appendix A — Gate commands

Windows PowerShell on his PC (the style the repo docs use); Linux equivalents drop the `.venv\Scripts` prefix.

**Gate B (backend)** — from `C:\co-pilot\trip\services\api`:
```
$env:APP_ENV="test"; $env:PYTHONPATH="."
.\.venv\Scripts\ruff check .
.\.venv\Scripts\ruff format --check .
.\.venv\Scripts\mypy app
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\python -m pytest ..\..\tests
$env:DATABASE_URL="sqlite:///./gate.db"; .\.venv\Scripts\alembic upgrade head; .\.venv\Scripts\alembic check; .\.venv\Scripts\alembic downgrade base
.\.venv\Scripts\python scripts\export_contracts.py --check
.\.venv\Scripts\pip-audit -r requirements.txt     # as CI does (pip install pip-audit first)
```
Pass = every command exit 0, zero failed/skipped-new tests; record the pass count (baseline today 628 + 3).

**Gate PG** — same `pytest` and `alembic` against Postgres/PostGIS (`docker compose up db`, then `$env:TEST_DATABASE_URL="postgresql+psycopg://trip:trip@localhost:5432/trip"`; run `alembic upgrade head; alembic check; alembic downgrade base` and `python -m pytest`). If Docker is unavailable, the CI job "backend on PostgreSQL/PostGIS" is the evidence.

**Gate M (mobile)** — from `apps\mobile`:
```
npm ci
npm run lint
npm run typecheck
npm test                       # baseline today: 124 passed, 10 suites
npx expo-doctor                # baseline: 18/18
npm run bundle:check           # Android + iOS Hermes bundles (JS only)
npm audit --audit-level=critical
```
Plus the CI-only checks: decode-uri-component resolves only to `0.5.0-cjs.1`; no server secrets in `dist` (`grep -rEi "(sk-ant-|ANTHROPIC_API_KEY|OPENAI_API_KEY|DATABASE_URL|postgresql\+psycopg)" dist` must find nothing).

**Gate CI** — the pull request's GitHub Actions run shows backend, backend-postgres, mobile and dependency-audit green (native-builds is manual and reported "blocked" without `EXPO_TOKEN`). Quote the run URL in the PR and in `IMPLEMENTATION_STATUS.md`.

**Reporting rule for every WP:** list each command, its exit code and the pass counts; list anything not run and why; list new unknowns; never claim device behaviour from an emulator.
