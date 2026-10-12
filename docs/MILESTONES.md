# Milestones and acceptance criteria

M0 — Monorepo, pinned versions, Expo Android/iOS dev builds, FastAPI health endpoint, migrations, typed API contract, CI. Evidence: reproducible commands, passing backend and mobile tests, both platform build logs or explicitly blocked.

M1 — Conversational itinerary planning (re-scoped 2026-10-12; absorbs validation, versioning, diff preview and approval from M2):
- Immutable import preserved byte-for-byte; version 1 derived deterministically; 2026-10-27 Monday/Tuesday discrepancy flagged and blocking until the user confirms the calendar date.
- Traveler profiles (ages, pets, mobility, allergies, diet, pace) with hard delete.
- Explicit, granular, revocable permission before any AI processing.
- Proposals from a rule parser and an AI proposer (mock in M1) share one closed edit-op schema; manual edits use the same ops.
- Version history with human-readable diffs; Draft → Published – Unverified / Travel-Ready only through explicit approval gated by deterministic validators.
- User-declared fixed times (08:30 tour, ~09:00 tour, 22:00 flight, 15:00 arrival, 20:00 event) are never moved, removed or re-timed by any edit; their clock (timezone) must be confirmed by the user.
- Evidence: backend + mobile automated tests, independent reviewer / QA / data-verifier / safety reports with findings resolved, Android and iOS JS bundles; native builds reported as blocked until credentials exist.
- CR-005 (added 2026-10-12): canonical place registry, aliases, provider ids, relationships, versioned source-attributed facts, accommodation catalog, private reservation matching, enrichment adapter interface, place-event (CR-003) and narration data structures, trip stops referencing place ids, curated pilot catalog. Minimal CR-006 dashboard endpoint.

M2 — Licensed routing provider adapter, buffer computation before fixed times, manual booking-change workflow with re-confirmation, replanning against live constraints. Evidence: missing ETAs remain unknown; fixed Antelope tour and 22:00 flight never silently move.

M3 — Opt-in GPS proximity, debounced narration, AI grounded in sourced place facts, offline trip pack, first CR-003 integrations. Evidence: simulated route with duplicates/no-network and manual tests on Android and iPhone.

M4 — Real-trip pilot readiness: user acceptance, accessibility, battery, privacy, flight buffers, field checklist; no unverified claims or high-severity defects. Real-world operational data remains subject to provider freshness.

M5 — CR-006 memories (photos, notes, favourites, timeline) and expense tracking (budgets, categories, multi-currency, booking-related expenses); private by default; reuses trip/place/reservation/user ids.

M6 — CR-007 billing: provider-independent interface, store billing rules (Apple/Google), tokenised payment references only; no live charges, refunds or subscription activation without explicit authorization. CR-004 booking intelligence (reservation imports beyond lodging, recommendations) is sequenced with M2/M6 as provider licensing allows.

Every milestone: architect proposes; implementer codes; reviewer and QA independently verify; data-verifier audits facts; human approves safety and booking changes.
