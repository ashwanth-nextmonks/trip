# End-to-end workflow transcript (real API, no mocks)

Recorded 2026-10-13 on Windows 11 by `services/api/scripts/demo_e2e.py` against `uvicorn app.main:app` (APP_ENV=development, dev header auth), with a freshly migrated SQLite file database (`alembic upgrade head`, revisions 0001-0003). Section 9 ran after the server process was killed and a new process was started on the same database file.

**Demo inputs are not facts.** Timezones and acknowledgements in section 7 (including "calendar date confirmed" for 2026-10-27 and America/Phoenix for the Antelope tour) were entered the way a traveler would, only to exercise the workflow. The real values still need your confirmation.

## 1. Load the Vegas trip
- `GET /health` → **200**
  - health: routing_provider=`none`, ai_proposer=`mock-llm-1`, auth=`dev_stub`
- `POST /v1/trips/import-pilot-fixture` → **201**
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/raw-imports` → **200**
  - trip `b885201f-b027-4bfa-b013-6a2b2748bdae`; original import sha256 `192147fc8ec44429…`, intact=True

## 2. Inspect a day (Day 7, 2026-10-27)
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/38b930a6-a3be-4d81-b1da-184f1611dfde` → **200**
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings` → **200**
  - weekday label in import: `Monday` (calendar: Tuesday)
  - stops: Horseshoe Bend, Lower Antelope Canyon, Las Vegas airport
  - fixed time: `08:30 tour reporting time (user-provided)` → time 08:30 (exact), zone `None` (unknown), status `user_declared`
  - fixed time: `~09:00 Lower Antelope Canyon tour (user-provided)` → time 09:00 (approx), zone `None` (unknown), status `user_declared`
  - fixed time: `22:00 flight (user-provided)` → time 22:00 (exact), zone `None` (unknown), status `user_declared`

## 3. Create a draft and request an edit (preview only)
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions` → **201**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/proposals` → **201**
  - proposal status `pending`, ops `[{"op": "remove_stop", "stop_key": "2026-10-27-i1"}]`
  - preview diff:
    > Day 7 (2026-10-27): removed Horseshoe Bend; unchanged fixed time (user-declared): 08:30 (zone unknown) tour reporting time; unchanged fixed time (user-declared): ~09:00 (zone unknown) Lower Antelope Canyon tour; unchanged fixed time (user-declared): 22:00 (zone unknown) flight
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807` → **200**
  - draft unchanged by preview: revision=1, Horseshoe Bend present=True

## 4. Attempts to modify fixed times are rejected
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/ops` → **422**
  - a manual op that targets a booking is rejected by the closed edit-op schema
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/proposals` → **201**
  - natural-language attempt → parse_status `not_found`, ops [], status `no_changes`
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/ops` → **200**
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807` → **200**
  - a valid soft-stop edit is allowed (revision now 2); fixed times still on day 7: True

## 5. Apply the previewed proposal (stale) and re-request
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/proposals/3dfff2f0-e4a6-480a-8ae6-c29c544650dd/apply` → **409**
  - the old proposal is refused as stale because the draft changed after it was made
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/ops` → **200**
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/proposals` → **201**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/proposals/8fd5337e-b595-48f1-8209-3e7f59c4001d/apply` → **200**
  - applied to draft: status `draft` (still a draft, not published)

## 6. Try to publish before the user resolves blockers
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807` → **200**
- `POST /publish` → **409** VALIDATION_BLOCKED; blocker codes: BUFFER_BEFORE_BOOKING_UNKNOWN, ROUTING_UNKNOWN, TZ_UNRESOLVED, WEEKDAY_MISMATCH

## 7. The traveler resolves what only they can confirm
  - DEMO INPUT, not a fact: the zones below are entered as a user would; the Antelope tour clock is set to America/Phoenix only to exercise the Arizona/Navajo advisory.
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings/9f7bc584-de92-5826-bc4c-4da9e2013395/timezone` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings/2734df8e-085d-5830-a58f-e466b691dd6b/timezone` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings/eb2c8da6-6ac8-5aea-b4db-f1189413e4f4/timezone` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings/95aefa6a-89bb-5d14-b13d-8939b47eb531/timezone` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings/50f92ea4-4ee2-5191-abe6-3fc205ad9ab4/timezone` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings/50f92ea4-4ee2-5191-abe6-3fc205ad9ab4/timezone` → **409**
  - re-confirming an already-confirmed clock is refused: `BOOKING_ALREADY_CONFIRMED`
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/validation` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/acknowledgements` → **200**
    - acknowledged BUFFER_BEFORE_BOOKING_UNKNOWN ×3
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/acknowledgements` → **200**
    - acknowledged ROUTING_UNKNOWN ×19
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/acknowledgements` → **200**
    - acknowledged TZ_ARIZONA_DST_ADVISORY ×2
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/acknowledgements` → **200**
    - acknowledged WEEKDAY_MISMATCH ×1
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/validation` → **200**
  - publishable=True, travel_ready=False (74 unverified items keep it from Travel-Ready)

## 8. Explicit approval
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807` → **200**
- `POST /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/publish` → **200**
  - published status: `published_unverified`; approved_by `e2e-demo-traveler`
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/bookings` → **200**
  - state saved to `e2e_state.json` for the post-restart check

## 9. After a full server restart: reload and confirm persistence
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae` → **200**
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807` → **200**
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/raw-imports` → **200**
  - ✅ published version is still the plan of record
  - ✅ status is Published – Unverified
  - ✅ content hash unchanged
  - ✅ Horseshoe Bend removed
  - ✅ fixed times unchanged
  - ✅ original import intact
  - ✅ approval recorded with bookings snapshot
  - ✅ not stale since approval
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions` → **200**
  - history: v1 imported, v2 published_unverified
- `GET /v1/trips/b885201f-b027-4bfa-b013-6a2b2748bdae/versions/e5644499-941e-4892-808e-a62e829ac807/diff` → **200**
    > Day 7 (2026-10-27): removed Horseshoe Bend; unchanged fixed time (user-declared): 08:30 (America/Phoenix) tour reporting time; unchanged fixed time (user-declared): ~09:00 (America/Phoenix) Lower Antelope Canyon tour; unchanged fixed time (user-declared): 22:00 (America/Los_Angeles) flight

