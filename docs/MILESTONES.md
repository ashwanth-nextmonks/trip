# Milestones and acceptance criteria

M0 — Monorepo, pinned versions, Expo Android/iOS dev builds, FastAPI health endpoint, PostGIS migrations, typed API contract, CI. Evidence: reproducible commands, passing backend and mobile tests, both platform build logs or explicitly blocked.

M1 — Immutable screenshot itinerary import, trip/group preferences, 7-day timeline, date mismatch flags, POI detail with source status. Evidence: imported fixture preserves original and displays 2026-10-27 Tuesday discrepancy.

M2 — Deterministic schedule validator, timezone engine, route provider adapter, hard booking constraints, replan preview/commit with diff. Evidence: fixed Antelope tour and 22:00 flight never silently move; missing ETAs marked unknown.

M3 — Opt-in GPS proximity, debounced narration, AI grounded in sourced place facts, offline trip pack. Evidence: simulated route with duplicates/no-network and manual tests on Android and iPhone.

M4 — Real-trip pilot readiness: user acceptance, accessibility, battery, privacy, flight buffers, field checklist; no unverified claims or high-severity defects. Real-world operational data remains subject to provider freshness.

Every milestone: architect proposes; implementer codes; reviewer and QA independently verify; data-verifier audits facts; human approves safety and booking changes.
