# ADR 0002 — Canonical place registry in M1 (CR-005)

Status: accepted (product owner request, 2026-10-12). Date: 2026-10-12.

## Context
The product owner required the canonical place model to be part of M1, not deferred. CLAUDE.md forbids fabricated POIs, coordinates, hours or status. Stops in the existing M1 trips are free-text names.

## Decisions
1. **One shared graph inside the existing service and database.** No separate service. Shared tables never reference users, trips or reservations. Private tables reference the graph, never the reverse.
2. **Identity.** Each place has a UUID primary key plus an optional unique slug for curated seeds. Duplicates are prevented on creation: same normalized name/alias, same type, overlapping containing area. Duplicates found later are *merged*: the record is kept with `merged_into_id`, never suggested again, and references to it block publishing until the user re-chooses.
3. **Facts are append-only versions.**
   - A new fact from the same source supersedes the old one; different sources coexist.
   - Disagreement is surfaced as `conflicting`.
   - Validity rules are enforced as database check constraints, not only in application code: unknown ⇒ no value; sourced claims; verified ⇒ expiry.
4. **Freshness over trust.** Expired facts are served as unknown, and narration referencing them stops playing.
5. **Licensing is data.** `data_providers` records storage, cache-duration, redistribution and attribution terms, enforced on ingest and on fact writes.
6. **Matching is deterministic and advisory.**
   - Signals: normalization, alias equality, provider-id equality, string similarity, containing-area boost, type penalty.
   - Outcomes: exact / ambiguous / weak / none.
   - Nothing auto-links. The user confirms a link (trip stop or reservation). Only curators change the shared catalog.
7. **Trip stops keep their typed name** and gain an optional `place_id`. Version-1 imports stay unresolved, and the stored content of old versions is untouched; new fields default on read.
8. **Coordinates** are allowed only alongside a sourced coordinates fact (DB check). The PostGIS geography column and spatial index arrive with the first sourced coordinates (Postgres-only migration).
9. **Pilot seed.** Curated fixture, idempotent loader, quotes captured from pages fetched on 2026-10-12. Unsourced places are deliberately absent.

## Consequences
- Several trip stops can never resolve until sources exist. That is the intended honest state, and they keep Travel-Ready unreachable.
- Matching by name alone is weak for colloquial names ("Las Vegas airport" ranks North Las Vegas Airport first). This is why linking is manual.
- Curation tooling (merge, promote candidate, add sourced facts) is code-only in M1; it needs an authenticated curator role before production.
