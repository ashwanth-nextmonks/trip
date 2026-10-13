# Proposal: first real destination data provider adapter

Status: **proposal for review, not implemented.** No provider is called by the code today.

## Candidates checked (2026-10-13; only what the pages actually state is recorded)
| Provider | Data useful to us | Licence and terms found | Access rules found | Fit |
|---|---|---|---|---|
| **Wikidata** (wikidata.org) | Identity, multilingual names and aliases, cross-references to other identifiers, coordinates (when present, often with references) | Structured data "released into the public domain under Creative Commons Zero" ([Wikidata:Licensing](https://www.wikidata.org/wiki/Wikidata:Licensing)). The site footer notes "additional terms may apply" | "API requests to Wikimedia wikis must include a meaningful User-Agent header"; requests in series, not parallel; use `maxlag` for non-interactive tasks; cache when possible ([API:Etiquette](https://www.mediawiki.org/wiki/API:Etiquette)) | **Recommended first.** The licence is clear, and it fills identity, aliases and coordinates. Community-edited, so its claims are not "verified" by default |
| **NPS Data API** (nps.gov) | Parks, places, campgrounds, visitor centers ("operating hours"), alerts ("hazardous, potentially hazardous, or changing conditions"), events ([NPS Data API](https://www.nps.gov/subjects/digital/nps-data-api.htm)) | **No terms-of-use, licence, attribution or photo-rights statement found** on the developer, data-API or FAQ pages I could read | The key must be sent "as a request header (Authorization) and not as a query string parameter" ([FAQ](https://home.nps.gov/subjects/developer/faqs.htm)). A rate limit appeared only in search-result summaries, **not confirmed** on a fetched page | **Second, after a licensing review.** Very valuable for CR-003 alerts, but terms must be confirmed in writing first |
| Commercial place APIs | Hotels, restaurants, hours | Typically restrict storage and caching | — | Not proposed. Conflicts with the "store with provenance" model unless licensed explicitly |

## Recommended adapter: `WikidataPlaceProvider` (read-only)
**What it does**
- `discover(query)` searches entities by label in a requested language and returns QIDs.
- `fetch(qid)` returns a `NormalizedPlaceRecord` with:
  - the label and aliases, keeping per-language tags (Navajo, Spanish and other scripts are supported by the new normalizer);
  - a type mapping from a small, reviewed allow-list of Wikidata classes to our `place_type`; anything else becomes a candidate with no type claims;
  - external ids that Wikidata cross-references (e.g. IATA code, other registries), stored as `place_external_ids` with provider `wikidata` and the QID;
  - coordinates as a `coordinates` fact with `claim_status = "unverified"`, unless the statement carries a reference to an authoritative source.

**How results are stored and matched**
- Ingestion goes through the existing `enrichment.ingest`. A new QID matching only by name becomes a **candidate** flagged as a possible duplicate, and a curator merges or promotes it. No auto-merge.
- `places.lat/lon` is filled only when a curator accepts a coordinates fact (`ck_latlon_sourced`).
- Every response is stored as a `Source` with the entity URL, `retrieved_at`, the entity revision id, and a `content_sha256` (closes the snapshot gap).

**Licensing and caching constraints encoded in `data_providers`**
- `storage_allowed=true`; `redistribution_allowed=true` (CC0); `attribution_required=false`, though we still show the source link.
- `max_cache_seconds = 30 days` (our own freshness policy; CC0 imposes none).
- Every request sends `User-Agent: AITripCompanion/<version> (<contact>)`, uses `maxlag`, runs in series with exponential backoff, and HTTP-caches by entity revision.

**Trust rules**
- Wikidata facts never become `verified` on their own: community edits can be wrong or vandalised.
- They can raise a claim to `verified` only when the Wikidata statement references an official source **and** a curator confirms against that source.
- Never used for operating hours, closures, safety, permits or prices.

**Failure behaviour:** a timeout, rate limit or malformed entity results in **no record** (unknown), never a guess. This is already enforced by the enrichment pipeline and the CR-003 contract rules.

**Tests before merge**
- Recorded fixtures of real responses, stored with their licence.
- Normalization across scripts.
- Duplicate flagging against the pilot catalog.
- Coordinates kept unverified.
- Rate-limit backoff.
- No network in unit tests; one opt-in live smoke test.

## NPS adapter (after licensing review)
**Before any code:**
1. Obtain the NPS API terms of use in writing.
2. Confirm caching, storage and redistribution rights, and photo rights. Photos may carry third-party copyright.
3. Confirm the current rate limits.

**Then:**
- Map `alerts` to `place_status_events` (CR-003) with a short TTL, and `places`/`visitorcenters` to facts.
- The API key lives in server configuration only.
