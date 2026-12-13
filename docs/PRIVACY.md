# Privacy and data handling (M1)

Not a legal review. Before any real deployment, a privacy/legal review is still required.

## What is collected
| Data | Where | Why | Retention |
|---|---|---|---|
| Original itinerary import (exact text) | Server `raw_imports` | Immutable source of truth | Until the trip or account is deleted |
| Itinerary versions, fixed times, acknowledgements | Server | Planning, history, approval | Until the trip or account is deleted |
| Traveler profiles (label, age, pet, mobility, allergies, diet, pace) | Server | Flag conflicts only where a verified source exists | Until the traveler, trip or account is deleted (hard delete) |
| AI permissions (scope, policy version, text hash, timestamps) | Server | Proof of consent | Until the trip or account is deleted |
| Text typed into change requests | Server `edit_proposals.input_text` | Show what was asked | Redacted 30 days after the proposal is decided |
| Stored write responses (idempotency) | Server | Safe retries | 24 hours; deleted with the trip or traveler |
| Audit log (ids, actions, field names; no profile contents) | Server | Accountability | 400 days, or until the trip or account is deleted |
| Trip tombstone (trip id, owner user id, deletion time; **no** title, dates, bookings or other trip content) | Server `trip_tombstones` | Lets the owner's other devices confirm "you deleted this trip on this server" (`GET /v1/trips/{id}/status`) before removing their offline copy; a 404 alone is not proof because trip deletion is hard | 400 days after the delete (same as audit events; **TTL pending product-owner confirmation**). Erased immediately by `DELETE /v1/me`, which writes no new tombstones |
| Server instance id (one random UUID per server database, creation time) | Server `server_instance` | Lets a device tell "deleted on this server" from "this is a different or reset server"; returned by the status endpoint and in offline manifests | Lifetime of the database. Not personal data: one row for the whole server, linked to no user |
| Curation staff records: roles, curation audit log (actor id, action, catalog ids), proposer/approver ids on fact proposals | Server | Accountability for published shared facts | Audit: 400 days. Proposals: kept with the catalog. Roles: removed with the account |
| Source snapshots (verbatim public pages, no user data) | Server | Re-proving quoted evidence | Only where the provider licence allows storage; deleted when the licence cache period ends |
| Imported reservations (property name, address, dates, provider ref, **masked** confirmation number) | Server `reservation_imports`, `reservation_matches` (private to the trip) | Match a booking to a catalog property | Until the trip or account is deleted |
| Private place candidates (names the user submitted that are not in the catalog) | Server `place_candidates` | Keep unresolved user places without publishing them | Until the trip or account is deleted; never published without curator verification |
| Shared place catalog (CR-005) | Server `places`, `place_facts`, … | Destination knowledge | Contains **no** user, trip or reservation data |
| Offline trip package, downloaded only when the user taps **Download trip for offline use**: itinerary, saved place facts with sources, fixed times, the user's reservations (property name, locality, dates, **masked** confirmation; no street address); no profiles, no location | Device, app-private SQLite `offline-packages.db`. Everything is sealed with AES-256-GCM using a random **per-trip** key held by expo-secure-store (Android Keystore). Only ids, state, the trip end date, timestamps and the server identity it came from (API base URL, owner id, server instance id) are in clear | Reading the trip without a connection | The user removes it (including by answering **Remove from this device**), deletes the trip or the account, or the server it came from **confirms** the owner deleted the trip (`GET /v1/trips/{id}/status` answering `deleted` for the same URL, owner and server instance). A trip missing from the list, a 404 or any error never removes it: the app keeps it and asks. It is also removed 30 days after the trip ends. Removal destroys that trip's key (crypto-shredding), with `secure_delete` and a WAL truncation |
| Offline-copy keep decisions (trip id, server key = API base URL + owner id, observed server instance id, decision time; no trip content) | Device, same SQLite database `offline-packages.db`, in clear | Not asking again about a copy the user chose to keep after the server could not confirm its trip | Until the server state changes (trip listed or active again, a different server instance) or the copy is downloaded again; always deleted with the copy, by "Remove all offline copies" and by "Delete all my data". "Decide later" stores nothing |
| Legacy automatic itinerary snapshot (earlier builds only) | Device kv-store | Retired | Deleted at app start; no longer written |

**Not collected in M1:** location (no location permission or API is used), contacts, photos, microphone, background activity, or analytics.

## AI processing
- Off by default.
- `ai_edit_proposals` lets the assistant process dates, day numbers, place names and the user's request text.
- `share_profiles_with_ai` adds traveler labels, pet status, mobility needs and pace. **Ages, allergies and diet are never sent.**
- Consent is bound to the exact text shown (SHA-256) and to the policy version.
- Revoking either scope takes effect immediately and voids pending AI proposals.
- M1 uses an on-server mock model. A third-party model provider needs a new consent text that names that provider.

## Deletion
- `DELETE /v1/trips/{id}` removes the trip and everything under it (database cascades plus explicit audit cleanup). In the same commit it records a content-free tombstone (trip id, owner id, time) so the owner's other devices can confirm the deletion; see the table above for its retention.
- `DELETE /v1/me` removes every trip, profile, consent, audit, idempotency and trip-tombstone row for the user, and writes no tombstones for the trips it erases. The user's other devices then get `404` for those trips, which is not confirmation, so they must ask before removing an offline copy. It also removes the user's curation roles. It does **not** remove curation audit events or the proposer/approver ids on fact proposals. Those record staff actions on shared catalog data (who published which fact) and are kept for 400 days for accountability. Curation endpoints never read or return trips, reservations, profiles or private place candidates.
- The app offers "Delete trip" and "Delete all my data". Both also remove the offline copy from this device and destroy its key(s). "Delete all my data" needs a connection, because it deletes server data. Two device-only actions work offline and leave the server unchanged: "Remove offline copy" (per trip) and "Remove all offline copies from this device".
- **Backups:** Android backup and device-to-device transfer are disabled (`allowBackup=false`). The keys never leave the keystore anyway. If a copy is ever restored without its key, the app reports it as damaged and replaces it on the next refresh; it never shows partial data. iOS backup exclusion is not implemented yet (no iOS build exists).

## Retention job
Run `python scripts/purge_expired.py` from `services/api` daily (`app/retention.py`). Scheduling it is a deployment task and is **not configured yet**.

## Encryption decision (updated 2026-10-22)
Offline data on the device is encrypted (see the table above and `docs/OFFLINE_PACKAGE.md`). The earlier unencrypted automatic snapshot is retired and wiped at app start. Server data in transit must use HTTPS: non-development app builds refuse plain `http://` API URLs. Not yet done: screenshot and app-switcher protection for the bookings screen, and iOS backup exclusion.

## Authentication
M1 uses development-only header authentication. The server refuses it unless `APP_ENV` is explicitly `development` or `test`, and checks this per request. Production authentication is a prerequisite for any real deployment.
