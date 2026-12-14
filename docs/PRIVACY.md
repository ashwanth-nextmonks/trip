# Privacy and data handling (M1)

Not a legal review. Before any real deployment, a privacy/legal review is still required.

## What is collected
| Data | Where | Why | Retention |
|---|---|---|---|
| Original itinerary import (exact text) | Server `raw_imports` | Immutable source of truth | Until the trip or account is deleted |
| Itinerary versions, fixed times, acknowledgements | Server | Planning, history, approval | Until the trip or account is deleted |
| Traveler profiles (label, age, pet, mobility, allergies, diet, pace) | Server | Flag conflicts only where a verified source exists | Until the traveler, trip or account is deleted (hard delete) |
| AI permissions (scope, policy version, text hash, **AI provider id and consent text version**, timestamps) | Server | Proof of consent, for the provider named in the text | Until the trip or account is deleted |
| AI usage records (provider id, model id, status, token counts, timestamp; **no prompt or response text**) | Server `ai_usage` | Per-user rate limit and global monthly budget | Unlinked from your account and trip (`user_id` and `trip_id` cleared) after 24 hours; deleted after 400 days. Deleting a trip detaches its rows at once (`trip_id` cleared); deleting the account unlinks them from your account at once (`user_id` and `trip_id` cleared), so the global budget still counts their tokens. A call that never finished ("reserved" for more than an hour) is marked as an error |
| Sign-in identity (OIDC mode, not yet usable) | Server `users.id` | Account key | `oidc_` + SHA-256 of issuer and subject; the raw subject is never stored. Removed with the account |
| Sign-in access token (OIDC mode, not yet usable) | Device, expo-secure-store (`WHEN_UNLOCKED_THIS_DEVICE_ONLY`) | Authenticating API calls | Cleared on sign-out, on a 401 from the server and on "Delete all my data". Never logged |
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
| Offline trip package, downloaded only when the user taps **Download trip for offline use**: itinerary, saved place facts with sources, fixed times, the user's reservations (property name, locality, dates, **masked** confirmation; no street address); no profiles, no location | Device, app-private SQLite `offline-packages.db`. Everything is sealed with AES-256-GCM using a random **per-trip** key held by expo-secure-store (Android Keystore). Only ids, state, the trip end date, timestamps and the server identity it came from (API base URL, owner id, server instance id) are in clear | Reading the trip without a connection | The user removes it (including by answering **Remove from this device**), deletes the trip or the account, or the server it came from **confirms** the owner deleted the trip (`GET /v1/trips/{id}/status` answering `deleted` for the same URL, owner and server instance). A trip missing from the list, a 404 or any error never removes it: the app keeps it and asks. **The trip's age never removes it** (the former automatic removal 30 days after the trip is gone): once the trip ended more than 30 days ago the trip list suggests Keep / Remove / Decide later (see below). Removal destroys that trip's key (crypto-shredding), with `secure_delete` and a WAL truncation, and never deletes the trip on the server. Readable only by the server-verified identity it was saved under (API base URL, owner id, server instance id); copies of another or unknown identity are locked and never decrypted ([ADR 0004](adr/0004-offline-access-binding.md)) |
| Offline-copy keep decisions (trip id, server key = API base URL + owner id, observed server instance id, decision time; no trip content) | Device, same SQLite database `offline-packages.db`, in clear | Not asking again about a copy the user chose to keep after the server could not confirm its trip | Until the server state changes (trip listed or active again, a different server instance) or the copy is downloaded again; always deleted with the copy, by "Remove all offline copies" and, for this account's copies, by "Delete all my data". "Decide later" stores nothing |
| Offline-copy retention choices (trip id, package id, `keep` or `later`, decision time, remind-after time; no trip content) | Device, same SQLite database, in clear | Not suggesting removal again too soon after the user answered the storage suggestion | Keep: 180 days; Decide later: 30 days; void after a re-download with new content. Always deleted with the copy, by "Remove all offline copies" and, for this account's copies, by "Delete all my data" |
| Offline identity binding (API base URL, server-verified owner id = internal `users.id`, server instance id, auth mode, verification time, active/rejected; **no** token or credential) | Device secure store (`trip.auth.offline_binding.v1`), this device only, readable only while unlocked | Deciding which offline copies the current sign-in may read, including offline | Until sign-out (deleted), replaced by the next verified sign-in; deleted (or, if that fails, marked `rejected`) as soon as a sign-in as another account starts (written back only if that sign-in is cancelled or fails with the credential unchanged); kept as `rejected` after an authoritative rejection (a 401, or a 403 with code `UNAUTHENTICATED`, `SESSION_REVOKED` or `ACCOUNT_DISABLED`) until the user explicitly signs in again. Persisting a rejection is best effort: if storing `rejected` fails the binding is deleted, if that fails the signed-out marker is written; if all three secure-store writes fail the lock holds only until the app restarts |
| Signed-out marker (the value `1`; no identity) | Device secure store (`trip.auth.signed_out.v1`) | Keeping a cold start signed out after a sign-out (also when a later sign-out step failed and a credential stayed on the device), and after a rejection that could not be stored in the binding | Written first on every sign-out; cleared once a credential the user explicitly signed in with afterwards is verified by the server |
| Legacy automatic itinerary snapshot (earlier builds only) | Device kv-store | Retired | Deleted at app start; no longer written |

**Not collected in M1:** location (no location permission or API is used), contacts, photos, microphone, background activity, or analytics.

## Offline copies: access, retention and removal
- **Access:** a copy opens only for the server-verified identity it was saved under. Sign-out locks every copy at once and keeps it, and so does a session the server rejects (it stays locked until the user signs in again, also after a restart) and switching to another account (even without a connection). Locked copies show only their size; nothing about them is decrypted or shown. See [ADR 0004](adr/0004-offline-access-binding.md).
- **Legacy copies** saved before identities were recorded stay locked. They are recovered only when the user taps "Check if this copy is mine" and the server's current package matches the stored one exactly. A copy whose content no longer matches cannot be recovered; the user can remove it and download the trip again.
- **Retention:** no age-based deletion. Once a trip ended more than 30 days ago, the trip list shows one inline suggestion (no notification or modal):
  - **Keep:** not suggested again for 180 days.
  - **Decide later:** not suggested again for 30 days.
  - **Remove:** after confirmation, removes the copy and its key from this device only.

  A re-download with new content starts over. A confirmed deletion from the copy's own server still removes the copy, even after Keep.
- **Removal from the device never deletes the trip on the server.** Only "Delete trip" and "Delete all my data" delete server data.
- **Device-level limitations:**
  - Anyone holding the unlocked phone while a binding is active can read that owner's copies.
  - Rooted devices, memory forensics, OS screenshots and the app-switcher thumbnail are not protected against.
  - Ids, the trip end date, timestamps, sizes, the server identity, keep decisions and retention choices are stored in clear on the device.
- **Production and preview builds** have no sign-in until OIDC lands, so every offline copy on them stays locked.

## AI processing
- Off by default.
- `ai_edit_proposals` lets the assistant process dates, day numbers, place names and the user's request text.
- `share_profiles_with_ai` adds traveler labels, pet status, mobility needs and pace. **Ages, allergies and diet are never sent.**
- Consent is bound to the exact text shown (SHA-256) and to the policy version.
- Revoking either scope takes effect immediately and voids pending AI proposals.
- The consent text names the AI provider that processes the data (ADR 0005). Each grant records that provider's id and the consent text version. If the server switches `AI_PROVIDER`, earlier grants stop counting and the user is asked again before any AI call. Grants made before 2026-12-13 named no provider and must be given again.
- M1 still uses only the on-server mock model. A third-party provider additionally needs owner approval, data-processing terms and a legal review of its consent wording before it is registered.
- When AI is turned off (`AI_PROVIDER=disabled`) or the monthly budget is used up, no data is sent to any model, and the app says the assistant is unavailable. The rule-based editor keeps working.
- Model API keys live only in the server environment (`AI_API_KEY`, reserved). They are redacted in settings output and are never returned by the API or bundled into the app.

## Deletion
- `DELETE /v1/trips/{id}` removes the trip and everything under it (database cascades plus explicit audit cleanup). In the same commit it records a content-free tombstone (trip id, owner id, time) so the owner's other devices can confirm the deletion; see the table above for its retention.
- `DELETE /v1/me` removes every trip, profile, consent, audit, idempotency and trip-tombstone row for the user, and writes no tombstones for the trips it erases. The user's other devices then get `404` for those trips, which is not confirmation, so they must ask before removing an offline copy. It also removes the user's curation roles. It does **not** remove curation audit events or the proposer/approver ids on fact proposals. Those record staff actions on shared catalog data (who published which fact) and are kept for 400 days for accountability. Curation endpoints never read or return trips, reservations, profiles or private place candidates.
- The app offers "Delete trip" and "Delete all my data". Both also remove the offline copy from this device and destroy its key(s). "Delete all my data" removes only this account's offline copies (those the current sign-in may open); copies saved by earlier app versions, another sign-in or another server stay locked on the device and can be removed with "Remove all offline copies from this device". It does not start while an offline download is running, and if any of this account's copies could not be removed it says so (without naming them) and points to where they can be removed. "Delete all my data" needs a connection, because it deletes server data. Two device-only actions work offline and leave the server unchanged: "Remove offline copy" (per trip) and "Remove all offline copies from this device".
- **Backups:** Android backup and device-to-device transfer are disabled (`allowBackup=false`). The keys never leave the keystore anyway. If a copy is ever restored without its key, the app reports it as damaged and replaces it on the next refresh; it never shows partial data. iOS backup exclusion is not implemented yet (no iOS build exists).

## Retention job
Run `python scripts/purge_expired.py` from `services/api` daily (`app/retention.py`). Scheduling it is a deployment task and is **not configured yet**.

## Encryption decision (updated 2026-10-22)
Offline data on the device is encrypted (see the table above and `docs/OFFLINE_PACKAGE.md`). The earlier unencrypted automatic snapshot is retired and wiped at app start. Server data in transit must use HTTPS: non-development app builds refuse plain `http://` API URLs. Not yet done: screenshot and app-switcher protection for the bookings screen, and iOS backup exclusion.

## Authentication
M1 uses development-only header authentication. The server refuses it unless `APP_ENV` is explicitly `development` or `test`, and checks this per request. Production authentication is a prerequisite for any real deployment.

An OIDC bearer-token mode exists as a seam (ADR 0005): tokens are verified on the server with an asymmetric-algorithm allow-list, and a production server refuses to start with dev auth or incomplete OIDC settings. No sign-in provider is chosen and key fetching is not wired, so this mode currently refuses every request (503) rather than letting anyone in.
