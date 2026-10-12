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

## Addendum (2026-10-12, after independent review)
- **Normalization:** script-independent. Casefold, strip combining marks, keep letters of every script. Empty normalized names are rejected and never match. (Earlier ASCII stripping collapsed 東京 and 北京 to "".)
- **Evidence vs curator note:** `evidence` holds verbatim source text only. Context goes in `curator_note`. Database constraints: a verified fact or relationship needs evidence; a verified relationship needs an expiry; every known fact value needs an expiry, including folklore. One current fact per (place, key, language, source), with NULL sources coalesced.
- **Licensing on every catalog write:** aliases, external ids, relationships and facts go through `_licensed_expiry`. Attribution and redistribution flags are returned with every fact's source.
- **Merges** only into an active place; no chains or cycles. Enrichment follows merges to the surviving record.
- **Aliases** cannot give two places of the same type the same name unless explicitly allowed (genuinely shared names).
- **Place events** are compared with the stop's local day, using its confirmed IANA zone. If the zone is unknown, the widest possible day (UTC+14..UTC−12) is used, so nothing is missed.
- **Narration** needs fact confidence ≥ 0.7, and every approval rule is re-checked at play time.
- **API naming:** a catalog record's lifecycle is exposed as `record_status`, so it can't be read as "open".
- **Reservations:**
  - confirmation numbers are masked, revealing at most 4 characters and never more than half the number;
  - the full number never enters the idempotency hash;
  - validation errors never echo submitted values;
  - users can delete a single reservation;
  - each reservation gets at most one candidate.
- **Known limits:** the catalog is loaded into memory for each match (fine for the pilot, not at scale; an indexed prefilter such as Postgres trigram is needed before regional data grows). The dashboard groups trips by the server's date. Capture snapshots or hashes of fetched pages are not stored.
