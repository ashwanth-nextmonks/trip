# Paste into Claude Code from this repository root

Read CLAUDE.md, docs/PRD.md, docs/ARCHITECTURE.md, docs/IMPLEMENTATION_STATUS.md, and fixtures/vegas_2026.json before editing.

You are continuing a REAL partially implemented Expo + FastAPI project, not starting from scratch. First run the existing API tests, inspect the Expo dependency tree, run npm install / npx expo-doctor / tsc, and report actual output. Do not invent test results.

Assign architect agent: propose small, testable milestones and acceptance criteria for production authentication, PostGIS persistence, API contracts, trip onboarding and traveler group preferences, permission-based itinerary suggestions, conversational revision preview/approve with deterministic constraints, and Travel Guardian. Do not bypass human review for booking or safety decisions.

Assign implementer agent: implement one vertical slice at a time with tests, beginning with a persisted trip model and editable timeline. Preserve fixture import immutably. Use migrations. Never invent travel facts. External information must carry provenance and timestamps.

Assign reviewer agent: inspect each diff independently, security/privacy, architecture and correctness. Assign qa-engineer: run backend tests, mobile typecheck, Android/iOS build checks and negative tests. Assign data-verifier: audit route/timezone/booking/trail claims. Add safety-privacy-reviewer agent to inspect emergency and location flows.

Requirements: Android and iOS from day one; user grants permission before AI generates a suggested itinerary; manual and conversational edits show diff and require explicit approval; no unverified plans published; user-initiated native emergency dialer only, no assumed 911 text capability; location opt-in; no real emergency calls in tests.

Do not declare M0/M1 complete until both platform build evidence and CI gates exist. Show commands, actual results, blockers and remaining risks. Stop at milestone boundary for human signoff.
