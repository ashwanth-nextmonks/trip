# Design: indexed place search, basic curation, unified search/chat (CR-005 extension)

Status: **proposal for review, not implemented.** Scope comes from the "Search & Curation Clarification" (2026-10-13):
- extend CR-005 with basic destination curation and a unified customer search/chat interface;
- reuse PostgreSQL/PostGIS and the existing typed itinerary actions;
- defer advanced search infrastructure and a full curation dashboard.

**Constraint:** no dedicated search engine and no graph database.

## 1. Indexed place search (PostgreSQL/PostGIS only)

**Status (2026-10-21): a minimal version is implemented** (`app/places/search.py`, `search_index.py`, migration 0005, `GET /v1/places/search`, `GET /v1/places/search/capabilities`). It differs from the sketch below in these ways:
- **Prefilter:** the local PostgreSQL 16.2 build has neither `pg_trgm` nor PostGIS. So the prefilter is a plain btree table of pg_trgm-style trigrams (`place_name_grams`) that runs identically on PostgreSQL and SQLite.
  - Candidates are exact name/alias hits (never cut off), plus up to 200 by trigram Jaccard similarity, plus a separate typed pass. Then the unchanged `rank()` runs.
  - If the cut-off was reached, `index.truncated` is reported and disambiguation is forced.
- **Capabilities:** PostGIS and pg_trgm are probed at runtime: installed / available / absent, and PostGIS is exercised with `ST_MakePoint`. There is no spatial search, because no place has sourced coordinates.
- **Containment:** containing areas are walked only for the candidates, in SQL, and each area is marked `verified` only through verified, unexpired relationships.
- **Not done:**
  - `place_ancestors` closure table and the `geog` column.
  - The 1M-row p95 benchmark: untested. The reviewer measured about 1 s per search at 20k places on SQLite before containment was limited to candidates.
  - Common trigrams still scan large parts of the table.
  - The unified box is `POST /v1/trips/{id}/assist` with deterministic routing to the existing proposal flow or to search. The "question about a place" branch is **not** implemented.
- **Known gaps:**
  - `normalize_name` strips Devanagari vowel signs (it predates this work, and limits recall for such names).
  - `/assist` returns 200 even when it creates a proposal (`/proposals` returns 201).
  - "Las Vegas airport" ranks North Las Vegas Airport first because no source gives Harry Reid that name. It is flagged for disambiguation with an airport-code check and is never selected.


### Why
`rank()` currently loads the whole catalog into Python for each request. That's fine for 28 places but not for regional data (thousands to millions of rows). The fix is a **database prefilter**: SQL finds a bounded candidate set using indexes, and the existing deterministic `rank()` scores only that set. Scoring and ambiguity rules stay in one tested place.

### Schema additions (one migration; Postgres-specific parts guarded by dialect)
```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;      -- trigram similarity
CREATE EXTENSION IF NOT EXISTS postgis;      -- already in the target stack

-- one row per searchable name (canonical + aliases), already normalized by app code (normalize_name)
CREATE TABLE place_search_names (
  place_id   uuid/varchar REFERENCES places(id) ON DELETE CASCADE,
  name_norm  text NOT NULL,
  name_kind  text NOT NULL,            -- canonical | alias:<type>
  PRIMARY KEY (place_id, name_norm)
);
CREATE INDEX ix_psn_trgm  ON place_search_names USING gin (name_norm gin_trgm_ops);
CREATE INDEX ix_psn_exact ON place_search_names (name_norm);

-- containment closure (ancestors), maintained on relationship writes; replaces the in-memory ancestors_map
CREATE TABLE place_ancestors (place_id, ancestor_id, depth, via_claim_status, PRIMARY KEY (place_id, ancestor_id));

-- coordinates only once a sourced coordinates fact exists (ck_latlon_sourced already enforces the pairing)
ALTER TABLE places ADD COLUMN geog geography(Point, 4326);
CREATE INDEX ix_places_geog ON places USING gist (geog);
```
- **Name normalization stays in Python** (`normalize_name`, script-independent and tested). The database stores normalized strings, so there's no dependence on Postgres `unaccent` dictionaries or collations.
- **Synchronization:** `place_search_names` and `place_ancestors` are written in the same transaction as places, aliases and relationships, inside `service.py`'s existing write functions, which are the only write path.

### Query plan (one round trip, then the existing ranker)
```sql
WITH q AS (SELECT :norm AS n)
SELECT DISTINCT psn.place_id
FROM place_search_names psn, q
WHERE psn.name_norm = q.n                                   -- exact (btree)
   OR psn.name_norm % q.n                                   -- trigram similarity (GIN), threshold via pg_trgm.similarity_threshold
   OR psn.name_norm LIKE q.n || '%'                         -- prefix for type-ahead (GIN trgm supports it)
ORDER BY similarity(psn.name_norm, q.n) DESC
LIMIT 200;                                                   -- bounded candidate set
```
Optional filters, all indexed:
- `place_type = ANY(:types)`
- `place_id IN (SELECT place_id FROM place_ancestors WHERE ancestor_id = :within)` (the "within an area" boost becomes a filter or a join)
- `ST_DWithin(geog, :point, :radius_m)` when sourced coordinates exist (GiST)
- provider-id lookup through the existing unique `(provider_id, external_id)` index (direct hit, no fuzzy search)

The candidate ids are loaded into `CatalogEntry` objects and passed to the **unchanged** `rank()`. So exact/ambiguous/weak/none, the record-status filters and "no auto-link" are preserved. A test asserts that prefiltered ranking equals full-catalog ranking on the pilot and on synthetic datasets.

### SQLite (unit tests)
SQLite lacks `pg_trgm` and PostGIS. The prefilter uses a portable fallback: exact plus `LIKE` prefix on `place_search_names`, plus the in-memory path. Trigram and spatial queries are tested only on Postgres, in the CI `backend-postgres` job. Locally, the pgserver build lacks both extensions, so this can't be verified on this machine.

### Acceptance criteria
- p95 search under 50 ms on 1 million `place_search_names` rows in the Postgres CI job (synthetic data).
- Identical results to the in-memory ranker on the pilot catalog.
- No query reads private tables.

## 2. Basic curation (no dashboard)

**Status (2026-10-21): slice T-CR005-C1 is implemented** (`app/places/curation.py`, `curation_api.py`, migration 0004). It covers:
- sources with `content_sha256`;
- licence-gated snapshots;
- fact proposals with `checked_at` taken from the source's retrieval time;
- an admin-only queue;
- explicit four-eyes approval, revision history, conflict acknowledgement and a curation audit log.

The other write endpoints below (places, aliases, relationships, merge, promote) are **not** implemented yet. Operator runbook: [docs/CURATION.md](../CURATION.md).
**Goal:** let an authorised curator perform the handful of actions the catalog review needs, through audited API endpoints. No UI beyond what exists.

- **Role:** a `curator` role on users, checked server-side (`require_curator`). The dev header gets a curator flag only in development/test. **Production auth remains a prerequisite.**
- **Endpoints** (all idempotent, audited, using the existing service functions and their constraints):
  - `POST /v1/curation/places`: create an **active or candidate** place. Duplicate detection applies.
  - `POST /v1/curation/places/{id}/aliases`, `…/external-ids`, `…/relationships`, `…/facts`: each must reference a registered source and verbatim evidence for verified claims. Licensing is enforced. A fact re-check is just a new fact version with a new `checked_at`.
  - `POST /v1/curation/places/{id}/merge`: into an active place only.
  - `POST /v1/curation/candidates/{id}/promote`: turn a **private** candidate into a catalog **candidate** record, never straight to active. Copies only the name and type; **never** reservation data.
  - `POST /v1/curation/sources`: register a fetched document with provider, URL, `retrieved_at` and an optional `content_sha256` (new column) to close the snapshot gap.
- **Review queue:** `GET /v1/curation/queue` lists stale facts, unverified relationships, pending candidates, flagged duplicates and events nearing expiry. It's a list endpoint, not a dashboard.
- **Never:** curators cannot edit or see users' trips, reservations or profiles through curation endpoints.

## 3. Unified customer search/chat interface
**Goal:** one input where a traveler can search places, ask about their trip, or request a change. It reuses the existing typed itinerary actions, so there's no new way to change a trip.

- **Endpoint:** `POST /v1/trips/{id}/assist` with `{text, version_id, expected_revision, mode: "auto" | "search" | "change"}`.
- **Deterministic router (no model needed):**
  1. **Change request:** the text matches the rule parser, or AI consent is granted and the mock or real model returns ops. This becomes the **existing** `/proposals` flow: a typed edit-op preview, diff and validation, `requires_user_approval: true`. Applying and publishing use the existing endpoints and gates.
  2. **Place search:** the indexed search above returns `{outcome, suggestions}`. Linking a stop is the **existing** manual `resolve_place` op, offered as a button and never applied automatically.
  3. **Question about the trip or a place** ("is a guide required at Lower Antelope Canyon?"): answered only from stored, fresh, verified facts, with the citation (source URL, `checked_at`, evidence). If nothing qualifies, the answer is "Unknown — no current verified source", plus what would be needed. An optional LLM may only **rephrase** a deterministic, cited answer: it receives the cited facts, must return the same claims, and its output is checked so that every sentence maps to a cited fact id; otherwise the plain deterministic text is shown.
- **Response shape:**
  ```json
  {
    "kind": "proposal | search | answer | unknown",
    "proposal": {},
    "search": {},
    "answer": {"text": "", "citations": [], "unknowns": []},
    "requires_user_approval": true
  }
  ```
- **Mobile:** one text box on the trip screen (it replaces "Ask for a change"). Results render with the existing components (diff, `IssueList`, suggestion list), and every action button maps to an existing endpoint.
- **Privacy:** assist inputs follow the proposal retention rule (redacted 30 days after a decision). AI routing requires `ai_edit_proposals` consent.

## 4. Out of scope (deferred)
- Dedicated search engines and vector search.
- A full curation dashboard and bulk ingestion.
- Recommendations (CR-004), live alert ingestion (CR-003), memories and expenses (CR-006), billing (CR-007).
