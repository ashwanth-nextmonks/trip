# Curation runbook (T-CR005-C1, minimal)

There is no curation dashboard. These are the API calls a curator and a curation admin use to keep the shared place catalog current. Every write is audited, so nothing reaches travellers without a second person's explicit approval.

**Prerequisite:** production authentication does not exist yet. Today these endpoints only work with development header auth (`X-Dev-User`) in `APP_ENV=development` or `test`.

## Roles (operator only; no HTTP endpoint)
```powershell
cd C:\co-pilot\trip\services\api
.\.venv\Scripts\python scripts\grant_role.py grant  --user cora --role curator        --by "ops ticket 12"
.\.venv\Scripts\python scripts\grant_role.py grant  --user ada  --role curation_admin --by "ops ticket 12"
.\.venv\Scripts\python scripts\grant_role.py list
.\.venv\Scripts\python scripts\grant_role.py revoke --user cora --role curator        --by "ops ticket 13"
```
| Role | Can |
|---|---|
| `curator` | register sources, propose facts, read sources and fact history |
| `curation_admin` | everything a curator can, plus the review queue, approve/reject, and the audit log |

An admin cannot approve or reject their own proposal. This rule is enforced in the API and by the database constraint `ck_proposal_four_eyes`.

## Re-checking a fact (for example, an access or safety fact that has gone stale)
1. **Fetch the page yourself.** If you will store a snapshot, compute the SHA-256 of the snapshot text encoded as **UTF-8 without a BOM**. That is exactly what the server re-computes. `Get-FileHash` on a file saved with a BOM or CRLF line endings will not match. In PowerShell 7+:
   ```powershell
   $t = Get-Content page.txt -Raw -Encoding utf8
   [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($t))).ToLower()
   ```
2. **Register the retrieval** with `POST /v1/curation/sources`. Send `provider_id`, `source_type`, `url`, `retrieved_at` (with offset), `content_sha256` and, if the provider's licence allows storage, `snapshot_text`. The snapshot's UTF-8 SHA-256 must equal `content_sha256`. Snapshots are refused when the licence forbids storage. `scripts/purge_expired.py` deletes them once the provider's current licence no longer allows keeping them (storage revoked or cache period over).
3. **Propose the fact** with `POST /v1/curation/places/{place_id}/fact-proposals`. Send `key`, `value` (`null` = unknown), `claim_status`, `source_id`, `evidence` (a verbatim quote; required for `verified`), `expires_at` and `confidence`.
   - `checked_at` is always the source's `retrieved_at`, stored in UTC. Citing an old retrieval cannot make a fact look freshly checked.
   - A known value **must** cite a source. Without one, only "unknown" (`value: null`, `unverified`) can be recorded.
   - Evidence must be at least 8 characters. When a snapshot exists, the quote must appear in its visible text (HTML tags and entities removed, whitespace-insensitive). A match proves the quote is on the page, not that it supports the value; the reviewer checks that.
   - `expires_at` is the earliest of the requested expiry, the curation policy and the licence's cache period. All three are measured from the retrieval. The policy is 7 days for keys about access, closures, permits, hazards, safety, trails, roads, hours, status, difficulty, guides, fees or opening, and 30 days otherwise.
   - The proposal lists every published value it disagrees with (`conflicts` / `requires_acknowledgement`):
     - `conflict`: another document's current, fresh fact with a different value.
     - `supersedes_different_value`: this document's earlier value, which approval replaces.
4. **A different curation admin reviews** the queue with `GET /v1/curation/queue?window_days=7`. The reviewer must be neither the proposer nor whoever registered the source. They then either:
   - **Approves** with `POST /v1/curation/fact-proposals/{id}/approve`. Every check is re-run against the catalog and the provider's **current** licence. A proposal that would already be stale is refused. Any disagreement needs `"acknowledged_fact_ids"` listing exactly the facts in `requires_acknowledgement`. Conflicting documents both stay published, and readers see the key as `conflicting`; it is never silently resolved.
   - **Rejects** with `POST .../reject` and a `note`.
5. **On approval,** the fact becomes version n+1 and supersedes the version from the same source, or from an earlier retrieval of the same URL. An older retrieval can never supersede a newer one. To see every version and decision, use `GET /v1/curation/places/{place_id}/facts/{key}/history`.

## Review queue contents
- `pending_proposals`
- `stale_facts` (expired; travellers see them as unknown)
- `expiring_facts` (expire within the window)
- `conflicts`
- `unverified_relationships`
- `candidate_places` (shared catalog candidates only)

Private place candidates and reservations are deliberately excluded.

## Known limits
- **Development auth:** under `X-Dev-User`, anyone can claim any identity, so four-eyes approval is nominal. Proposals record `auth_mode: "dev"`, and facts curated this way must be re-reviewed once production authentication exists.
- **Enrichment bypass (latent):** `app/places/enrichment.py` still calls `add_fact` directly, without a proposal. No provider is connected and there is no HTTP path to it. It must be routed through proposals before any adapter is wired up.
- **Supersession lineage:** when one approval supersedes several earlier retrievals, only the newest prior version gets `supersedes_id`. The others become non-current without a back-link.
- **Snapshot hash scope:** the hash covers the stored UTF-8 text, not the raw HTTP bytes. It is re-verified each time the snapshot is used.
- **Notes:** `curator_note` and `decision_note` are staff text about public places. They are kept with the catalog and have no retention limit; do not put personal data in them.

## Not implemented (later slices)
- Creating places, aliases, external ids or relationships through the API.
- Merge and candidate promotion.
- Fetching pages automatically. Curators fetch and hash pages themselves; no provider adapter is connected.
