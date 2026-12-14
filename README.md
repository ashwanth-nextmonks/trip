# AI Trip Companion

Android + iOS Expo app and FastAPI backend. The pilot is an immutable Oct 21–27, 2026 Las Vegas–Utah–Arizona itinerary. Status (2026-12-13):
- **M1 is conditionally signed off (2026-10-21).** It is not approved for production or physical-device use.
- WP-01 (backend CI green) is merged to `main` ([PR #1](https://github.com/ashwanth-nextmonks/trip/pull/1)). On `main` CI, the backend, Postgres/PostGIS and mobile jobs pass.
- The dependency-audit job fails there on a critical cross-spawn advisory. WP-02 fixes it, but that fix has not run in CI yet.

See `docs/IMPLEMENTATION_STATUS.md` before relying on anything, and [docs/MVP_PLAN.md](docs/MVP_PLAN.md) for the work plan.

## Repository
- `services/api` — FastAPI, SQLAlchemy 2, Alembic, deterministic trip engine (`app/engine`), proposers (`app/proposers`), CR-005 place registry (`app/places`), CR-003 contracts (`app/live_intel`).
- `apps/mobile` — Expo SDK 54 / expo-router app.
- `packages/contracts` — generated OpenAPI, edit-op and live-intel JSON schemas (CI checks for drift).
- `fixtures/vegas_2026.json` — the user's original itinerary (never edited).
- `docs/` — PRD (incl. CR-003), architecture, milestones, ADRs, status, dependency register.

**Windows (VS Code, emulator / phone, LAN setup):** see [docs/RUN_WINDOWS.md](docs/RUN_WINDOWS.md).

## Backend
```bash
cd services/api
python -m venv .venv && .venv/Scripts/python -m pip install -r requirements-dev.txt   # macOS/Linux: .venv/bin/python
export APP_ENV=development            # required: dev auth is refused otherwise
export DATABASE_URL=sqlite:///./trip_dev.db   # or postgresql+psycopg://trip:trip@localhost:5432/trip (docker compose up db)
alembic upgrade head
python scripts/seed_places.py   # curated pilot place catalog (idempotent)
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
Checks: `ruff check . && ruff format --check . && mypy app && python -m pytest`. Postgres run: `TEST_DATABASE_URL=postgresql+psycopg://... python -m pytest`.
Regenerate contracts after API changes: `PYTHONPATH=. python scripts/export_contracts.py`.

## Mobile
```bash
cd apps/mobile
npm ci
cp .env.example .env     # set EXPO_PUBLIC_API_URL to your computer's LAN IP (Android emulator: http://10.0.2.2:8000)
npm run lint && npm run typecheck && npm test && npx expo-doctor
npm run bundle:check     # Android + iOS JS bundles (not a native build)
npx expo start
```
Native development builds: `npx eas-cli build --profile development --platform android|ios`. These need an Expo account, and iOS also needs an Apple Developer account. Never use `localhost` as the API host on a physical phone.

## Safety
No real emergency calls or messages in testing. The SOS screen only opens the phone dialer after the user confirms. The app collects no location in M1.
