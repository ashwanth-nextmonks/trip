# Offline trip package

**Status (2026-10-22):** itinerary, places and bookings are implemented and tested on Android emulators. They are **not tested on a physical phone**. Maps and audio are **not included** (see "Not included").

## What the user gets
Tapping **Download trip for offline use** on the trip screen saves a copy; nothing downloads automatically. The copy can be read with no connection, including after the app is force-closed and reopened.

- **Itinerary:**
  - The approved (published) schedule. Without one, the original import is used, labelled "Not approved".
  - Every day and stop, and fixed times with their IANA time zones.
  - Notes and overnights.
  - The validation checks, labelled "Recorded when this copy was saved".
- **Saved places:** catalog places the user linked to stops. Each fact reads "<value> · as checked <local time> by <source> · recheck due <date>".
  - Facts about changeable conditions (access, closures, permits, hazards, trails, roads, hours, status, fees, guides) add "Not live: conditions may have changed since it was checked."
  - After a fact's recheck date, or with no expiry at all, it reads "Unknown".
  - Conflicting sources read "Sources disagree; treat as unknown".
  - Coordinates appear only when a sourced fact backs them; none do today.
- **Bookings (private):** fixed times (from the approval snapshot when published) and the user's own reservations.
  - Confirmation numbers are only ever stored masked (`****1234`).
  - The original imported text of fixed times is not shown offline.
  - No street address is shipped.
- **Banners:**
  - "No live conditions: weather, road, park and closure status are not included, and travel times are unknown. Saved place facts were checked at the times shown and may have changed; check official sources before relying on them."
  - "Saved on this device · last confirmed with the server <local time>". After 24 hours without a refresh, it adds "may be out of date".
  - A danger banner when fixed times changed after approval.
  - The trip screen says when a newer plan version exists on the server.
- **Trust labels:** "Travel-Ready" is never shown from a device copy; the copy shows "Published – Unverified" instead.
- **SOS:** stays in the header of every screen, including the offline copy. It opens the phone dialer with 911 and never contacts anyone by itself.

## Format (`trip-offline-package/1`)
- **Endpoints:** both are owner-only and sent with `Cache-Control: no-store`.
  - `GET /v1/trips/{id}/offline-package` returns the manifest.
  - `GET /v1/trips/{id}/offline-package/parts/{itinerary|places|bookings}?package_id=` returns one part.
- **Parts:** canonical JSON (sorted keys, compact, UTF-8). The manifest lists each part's SHA-256 and byte length, and the part endpoint returns exactly those bytes. A golden fixture checks that the app's hashing matches the server's, byte for byte, for non-ASCII text.
- **Package id:** derived from the part hashes, so an interrupted download resumes across requests.
- **Changes mid-download:** if the trip changes between the manifest and a part request, the server answers `409 PACKAGE_CHANGED`. The app restarts the download automatically once and never mixes versions.
- **Manifest fields:** the trip dates are included (the device keeps the end date in clear for the storage recommendation; age never deletes a copy). `contains_live_conditions` is always `false`. Maps and audio are declared `not_included` with a reason. `server_instance_id` names the server database that produced the package (see below). It is not part of `package_id`, which addresses content only; the manifest is not signed, so adding it changed no package ids or part hashes.

## Confirmed deletion (server side)
Trips are hard-deleted, so a `404` (or a trip missing from `GET /v1/trips`) cannot tell "the owner deleted it" from "never existed here", "another user's trip" or "the server database was rebuilt from scratch". See `docs/adr/0003-confirmed-deletion-tombstones.md`.

- `DELETE /v1/trips/{id}` writes a content-free tombstone (trip id, owner id, `deleted_at`) in the same commit as the delete. Only the request that actually removed the trip row writes it (and the `trip.deleted` audit event); a concurrent second delete gets `404 TRIP_NOT_FOUND` and changes nothing.
- `GET /v1/trips/{id}/status` (owner-only, same dev auth as the other trip routes, `Cache-Control: no-store`):
  - `200 {"trip_id", "state": "active", "deleted_at": null, "server_instance_id"}` while the trip exists for this owner;
  - `200 {"trip_id", "state": "deleted", "deleted_at": "<ISO 8601 UTC>", "server_instance_id"}` when this owner deleted it on this server within the last 400 days;
  - `404 TRIP_NOT_FOUND` otherwise: another user's trip or tombstone, never existed, tombstone older than 400 days (ignored by the route even if the purge job has not run yet; same boundary as the purge), erased by `DELETE /v1/me`, or a database rebuilt from scratch. A 404 is never confirmation.
- `server_instance_id` is a random UUID stored once per database (migration `0006`, or lazily on first use for `create_all` databases). It changes when the database is rebuilt from scratch; a backup restore or a clone keeps it, because the row is copied with the data (see ADR 0003 for why that cannot cause a false deletion). The client should only trust `state: "deleted"` when the id matches the one in the stored package's manifest.
- The mobile rules for acting on these answers are in "Removal rules on the device" below.

## Who can open a copy (WP-OFFLINE-GAPS)
A copy belongs to a namespace: (canonical API base URL, owner id, server instance id, trip id). The owner and instance come only from the server's `GET /v1/session` answer (`owner_id` is the internal `users.id`), never from the app's own settings or the development user id. The app keeps the last verified answer as a binding in the secure store (`trip.auth.offline_binding.v1`, this device only, no token); see `apps/mobile/src/auth/session.ts`. Access is decided before anything is decrypted (`apps/mobile/src/offline/access.ts`; only `offline/package.ts` may import the decryption function, enforced by ESLint).

| Situation | Copy | User sees |
|---|---|---|
| Same owner and same server (URL and instance), session verified or using the saved binding offline | Readable | The copy |
| Another owner, another API URL or another server instance | Locked, never decrypted, not checked with the server | "Locked offline copy", its size, "This copy was saved by a different sign-in or server." |
| Any identity field unknown (copies saved before identities were recorded) | Locked, never adopted on sign-in; recoverable only by the explicit check below | Same generic locked row, plus "Check if this copy is mine" while verified |
| Explicit sign-out | Every copy locked at once; files and keys kept | "Sign in to open offline copies saved on this device." |
| Signed in again and verified as the same owner | Readable again | The copy |
| Live sign-in expired while offline, including an offline cold start | Readable through the saved binding (no online refresh needed) | The copy |
| Authoritative rejection after reconnecting: a 401, or a 403 with code `UNAUTHENTICATED`, `SESSION_REVOKED` or `ACCOUNT_DISABLED` | Locked until the user explicitly signs in again, also after a restart (a background check never unlocks it); copy, bookings and key kept | "Your session ended. Sign in again to open your offline copies." |
| Any other 403 (for example `CONSENT_REQUIRED`) | No change (a permission answer, not a rejected sign-in) | The copy |
| Switching to another account (development user), whatever the network does | The previous owner's copies lock at once, also after a restart; downloads are refused until the new identity is verified | Sign-in message |
| Network error, timeout, 5xx or malformed answer when checking the sign-in | No change | The copy |
| No established identity (first launch, missing or unreadable binding) | Every copy locked | Sign-in message |

A locked row shows no title, dates, trip id, owner or server, neither on screen nor in accessibility labels, and is never announced. It offers "Sign in" and "Remove from this device"; removal asks first (the dialog names nothing) and destroys the copy and its key. Whenever the session generation changes (sign-out, account switch, rejection), every screen is remounted, navigation returns to the trip list, open questions are cleared and cached keys are dropped. Downloads require a verified session and are refused (`LOCKED`) without reading or overwriting a stored copy of another or unknown identity. They are also refused if the request credential is not the verified one, and a download whose manifest arrives after a sign-out or account switch stops before reading, decrypting or writing anything. The locked-copy screen decrypts nothing (it shows the stored size only).

**Known limitation:** only development builds have a sign-in (development user). Production and preview builds have none until OIDC lands, so every offline copy on them stays locked. Design, threat model and the OIDC contract: [ADR 0004](adr/0004-offline-access-binding.md).

### Legacy copies (policy I)
A copy saved before identities were recorded has at least one NULL identity field. It stays locked, and signing in never adopts it. While the session is `verified`, its locked row also offers **Check if this copy is mine**. Nothing happens unless the user taps it. The check works as follows:
1. It runs under the per-trip lock and does **not** decrypt the copy.
2. It fetches `GET /v1/trips/{id}/offline-package` as the verified owner.
3. The manifest must name the same trip, carry exactly the stored `package_id` (stored in clear; content-addressed), and name the binding's server instance if it names one.
4. The app re-checks the session generation and state, then atomically fills only the NULL identity fields. A known field that differs (for example another owner) is never overwritten, and such a copy is not offered the check at all.

Any mismatch, `404`, network error or timeout changes nothing. A `401` (or a `403` with an auth-rejection code) also locks the session, as everywhere else; any other `403` changes nothing. In every failure case the row shows the same message: "We couldn't confirm this copy belongs to you. You can keep it or remove it from this device."

**Limitation:** a legacy copy whose content is no longer the server's current package (the trip changed since it was saved) cannot be recovered. The user can remove it from the device and download the trip again.

### Device-level limitations
- Anyone holding the unlocked phone while a binding is active can read that owner's copies; offline access exists for exactly this.
- Rooted devices, memory forensics, OS screenshots and the app-switcher thumbnail are out of scope.
- Ids, the trip end date, timestamps, sealed sizes, identity columns, keep decisions and retention choices are stored in clear in SQLite.

See ADR 0004.

## Removal rules on the device (WP-OFFLINE)
A copy and the bookings saved with it are removed automatically **only** after a positive, authenticated `state: "deleted"` answer for that exact trip id from the **same server identity** the copy was downloaded from. Every other case keeps the copy. Implemented in `apps/mobile/src/offline/reconcile.ts` (a pure planner, `planReconcile`, and an applier, `applyReconcile`).

**When it runs:**
- On the trip list, only after a fresh, successful `GET /v1/trips` (on focus, after import, on pull-to-refresh, and on the retry button). Listed trips need no further request. For each unlisted copy the app calls `GET /v1/trips/{id}/status`, with a 10-second timeout and strict parsing: `trip_id` must equal the requested id, `state` must be `active` or `deleted`, `deleted_at` must be consistent with the state, and `server_instance_id` must be a non-empty string.
- On the live trip screen after `404 TRIP_NOT_FOUND`: the same check for that one trip, of which only "remove after confirmed deletion" is applied. The 404 itself deletes nothing.
- Reconciliation runs only while the session is verified, and only for copies the verified identity may read. A locked copy (another owner, URL or instance, or unknown identity) is not looked up at all (its trip id is not sent to this server) and is not asked about: a question would show its title. A 401 (or a 403 with an auth-rejection code) locks the session (see above) and removes nothing.
- Immediately before a confirmed-deletion removal, under the per-trip lock, the run re-checks that the session generation is unchanged, still verified, and that the copy is still readable by it; otherwise nothing is removed. A run whose identity changed publishes no question or notice.
- The status calls can take up to their timeout, so the plan is re-checked against the device when it is applied: a confirmed-deletion removal runs under the per-trip lock and only if the copy still has the URL, owner and instance id that were matched (if it was re-downloaded meanwhile, for example from another server database, nothing is removed and the user is asked); no question is shown or announced for a copy the user removed or chose to keep during the check, or that was downloaded or refreshed during it (its package, activation time, last check time or server identity differ from what the question was planned from); a keep decision saved during the check is never undone by it, and the run updates a keep decision (to record an observed instance id) only if the decision it planned from is still stored unchanged, so a decision removed during the check (for example by a re-download) is not written back.

**Unfinished downloads on a confirmed deletion (deliberate):** the identity check is made against the trip's active copy, and the removal then deletes everything stored for that trip id, including an unfinished (`staging`) download of newer content that is still on the device. This is intended, not an oversight: the same server the copy came from has confirmed the trip deleted, an unfinished download cannot be opened offline, it is not matched to a server on its own (it records the identity that started it only so that another identity cannot read or resume it), and it could not be completed anyway (the server no longer serves the trip). A removal never races a running download: both take the same per-trip lock, so a download in progress makes the removal wait for the next check (BUSY) rather than delete under it.

**Same server identity** means all three match: the API base URL the copy was downloaded from (trailing slashes ignored), the owner it was downloaded for (the server-verified `owner_id` from `GET /v1/session`), and the server instance id verified with it. A missing (NULL) stored value is unknown and never matches.

| Situation | Copy | User sees |
|---|---|---|
| `deleted`, same URL, owner and instance id | Removed (copy, saved bookings, its key, keep decisions, legacy snapshot, and any unfinished download of the same trip: see below) | Dismissible notice, also announced to screen readers: "Trip <title> was deleted on the server; removed from this device." |
| `deleted` with another instance id than the copy's (server database replaced), or the copy is a download that never finished | Kept | Question that says the server reports the trip as deleted but the copy cannot be matched to it, so it was not removed |
| The copy records a different URL, owner or instance, or an unknown identity | Kept (locked); no status request | Generic locked row only, no question |
| `active` (the list was partial) | Kept | Nothing |
| Listed in a fresh trip list | Kept | Nothing |
| `404 TRIP_NOT_FOUND` (never existed here, another owner, database rebuilt from scratch, expired, purged or erased tombstone) | Kept | Question |
| 401, or 403 with an auth-rejection code (`UNAUTHENTICATED`, `SESSION_REVOKED`, `ACCOUNT_DISABLED`) | Kept; the session is locked | Session-ended message; no question |
| Any other 403 (a permission answer) | Kept | Question |
| 5xx, any other status, a non-API 404, malformed JSON, `{}`, a wrong `trip_id`, network error, timeout | Kept | Question |
| The trip list failed, was superseded by a newer request, or was empty or partial | Kept; a failed or superseded list checks nothing | Question only for unlisted copies whose status is not `active` |
| A standing "keep" decision for this trip on this server | Kept | Nothing, even if the reason changes (for example 404 to network error) |

**The question** is inline (not a modal) on the trip list next to "Saved on this device", on the offline copy screen, in the trip screen's offline panel, and on the trip screen after a 404. It names the trip with the title and dates from the local copy, says "This trip was not found on the server you are connected to (<host>)" plus the reason (unreachable, not allowed, unusable answer, different server or account, server data replaced, unknown origin, download not finished). Only when the server itself answered "deleted" but the copy could not be matched does it say "The server you are connected to (<host>) reports this trip as deleted, but this offline copy cannot be matched to that server, so it was not removed."; no other text mentions a deletion. Hosts are shown without any `user:password@` part. It offers:
- **Keep on this device:** stores a keep decision (below).
- **Remove from this device:** asks for confirmation, then removes the copy, its saved bookings, its key, its decisions and any legacy snapshot.
- **Decide later:** hides the question until the app restarts. Nothing is deleted or stored.

Each button's screen-reader label includes the trip title; the dates have a spoken label in words read from the ISO local dates ("21 October 2026 to 27 October 2026", no timezone conversion); the title is read once, in the heading. A new question or removal notice is announced once with `AccessibilityInfo.announceForAccessibility` (no live region as well, which would make TalkBack read it twice), and only while a screen showing it is **focused** (each screen registers for announcements on navigation focus and unregisters on blur). Screens stay mounted under the stack, and the trip list is its root, so being mounted is not enough: a check that finishes while SOS, a trip screen or any other screen is in front, or after the user left the trip screen that started it, is not spoken. The question or notice is still kept and shown on the next screen that lists copies, including the trip list when the user returns to it; returning does not announce it again (it is on screen in reading order, and re-announcing on every return would nag and compete with the screen change announcement). The notice's Dismiss button uses the accent fill (7.43:1 against the notice background; label 10.37:1).

**Keep decisions** are stored per trip and server key (API base URL plus owner), with the server instance id observed when the user decided (often unknown, because only a `200` status answer carries one; a later observed id is then adopted). A decision stops the question on later refreshes. It is cleared, so that the user can be asked again, when the trip is listed again, a status answer says `active`, the trip's live screen loads it, the copy is downloaded or refreshed again, the copy is removed (any path), or a later, known instance id differs from the stored one (database rebuilt from scratch or a different server).

**Age never removes a copy** (WP-OFFLINE-GAPS slice 7; this replaces the former automatic removal 30 days after the trip). `sweep` runs at every app start and removes only orphaned parts. It takes no server data. See "Storage recommendation" below.

**Policy (owner decision, open question):** a standing keep decision does not stop a confirmed same-identity deletion; that copy is still removed automatically, with the notice.

## Storage recommendation (replaces the 30-day deletion)
A copy stays on the device until the user removes it, or until its own server confirms the trip was deleted (above). The trip's age plays no part.

**When it appears.** Once a **readable** copy's trip ended more than 30 days ago (more than 30 full days after its last calendar day, UTC), "Saved on this device" on the trip list shows one inline card, **Storage suggestion** (`apps/mobile/src/offline/retention.ts`, `RetentionAdviceCard`). Locked copies never get a suggestion, because it would need their sealed dates.

**Choices.** It offers:
- **Keep:** not suggested again for 180 days.
- **Remove:** asks first, then removes this device's copy, its saved bookings and its key. The confirmation says that the trip on the server is not deleted or changed, and no server request is made.
- **Decide later:** not suggested again for 30 days. Nothing is removed.

**Reminder policy.** Keep and Decide later are stored per trip together with the `package_id` they were given for (SQLite table `offline_retention_choices`, schema version 2). A re-download with new content (a new `package_id`) resets them. They are removed with the copy and with every copy. A Keep does not stop a confirmed deletion from the copy's own server.

**Interruptions.** There are no notifications, modals or timers, and the suggestion is never repeated within its reminder period. It is announced to screen readers once per copy per app session, and only while the trip list is focused (the same rule as the questions above). Nothing is spoken over another screen.

**Removal never deletes the server trip.** Every device-only removal (Remove offline copy, Remove from this device, Remove all offline copies, the storage suggestion's Remove, and removing a locked copy) leaves the trip on the server unchanged. Only "Delete trip" and "Delete all my data" delete server data.

**Remove all offline copies** clears the questions, notices and "Decide later" choices only after it succeeded; if it fails (for example while a download is running) they stay, as do the copies.

## On the device
| Concern | Implementation |
|---|---|
| Persistence | App-private SQLite (`offline-packages.db`, WAL, `secure_delete=ON`). There is one package row (`staging` or `active`), and part rows have a foreign key with `ON DELETE CASCADE`. A partial unique index allows at most one active package per trip. |
| Checksums and integrity | SHA-256 and the byte length are verified on download, then again on every read after decryption. A failed read shows nothing (`corrupt`/"damaged") rather than partial data. Before saying "up to date", the app re-checks that the copy is readable. |
| Atomic activation | The old active package is deleted and the staging package promoted in one exclusive transaction, only after every part is verified. A working copy is never replaced by an incomplete one. |
| Interrupted downloads | Verified parts stay in `staging` and are reused ("resumed N part(s)"). A part can only be written into a staged package. Downloads and removals of the same trip are serialised, so neither can leave orphaned parts. Orphans from crashes are swept at start-up. |
| Storage check | Free space must cover twice the package plus a 200 MB reserve, or nothing is written. Android's reported free space includes a device-dependent system reserve apps cannot use; one emulator reported 182 MB while about 30 MB was writable. "Disk full" errors while writing (`SQLITE_FULL`, `ENOSPC`) are also reported as a storage problem, and the existing copy is kept. |
| Protection of private data | Each trip has its own random 256-bit key held by expo-secure-store (Android: encrypted with an Android Keystore key). The manifest (including the trip title) and every part are sealed with AES-256-GCM (`@noble/ciphers` 1.3.0). Each seal uses a random 96-bit nonce, with the trip, package and part as associated data. In clear: ids, state, the trip end date, timestamps, sealed sizes, the server identity, keep decisions and retention choices. Android backup is disabled. |
| Removal | Each path deletes the trip's rows (including keep decisions), truncates the WAL and destroys that trip's key: "Remove offline copy", "Remove from this device" (after the question above), "Delete trip", a confirmed deletion from the copy's own server (see "Removal rules on the device"), the storage suggestion's Remove, and removing a locked copy. A trip missing from the list, a 404, or the trip's age never removes a copy. "Remove all offline copies from this device" deletes every row and decision and destroys every key, even if the database cleanup fails. "Delete all my data" removes only the copies the current sign-in may read (with their rows, decisions, storage choices and keys); locked copies of other sign-ins, servers or unknown origin stay. |
| Server identity | Each package row stores, in clear, the API base URL, owner id and server instance id of the verified session it was downloaded under (set when staging and at activation). Added by a schema upgrade guarded by `PRAGMA user_version` (version 1; columns added only if missing); rows from before stay NULL, which means unknown, and such copies stay locked. There is no instance backfill: a copy with an unknown identity field is never adopted automatically, only through the explicit legacy check above. Version 2 adds the `offline_retention_choices` table; both upgrades are additive and never drop existing rows. |
| Keep decisions | Table `offline_keep_decisions` (trip id, server key, observed instance id, time) in the same database. A decision can only be stored while the trip has a copy, and is deleted with the copy, by "Remove all offline copies" and, for this account's copies, by "Delete all my data". |
| Retention | No age-based removal. Copies of trips that ended more than 30 days ago get an inline storage suggestion (Keep / Remove / Decide later); see "Storage recommendation". |
| Damaged copies | If a copy cannot be decrypted (for example after a restore without the keystore), it is shown as damaged. The next refresh replaces it. |
| Legacy snapshot | The earlier automatic, unencrypted kv-store snapshot is no longer written and is deleted at app start. |

## Not included
- **Offline maps:** no licensed offline map SDK or provider is configured (no Mapbox/MapLibre package, no tiles licence). This is blocked on a provider and licensing decision.
- **Audio narration:** there are no approved, source-grounded narration scripts and no licensed audio or TTS provider. Narration must cite current facts, which the catalog requires before approval. This is blocked on content approval and a provider.

## Known limits
- Screenshot and app-switcher protection for the bookings view is not implemented.
- iOS backup exclusion is not implemented (no iOS build exists yet).
- Offline copies are bound to the server-verified identity (ADR 0004), but production and preview builds have no sign-in until OIDC, so every copy on them stays locked.
- The server rebuilds the package for every part request. That is fine for the pilot, but with a paid routing provider the built package should be cached by `package_id`.

## Tests
- **Backend:** `services/api/tests/test_offline_package.py`; confirmed deletion and the server instance id: `services/api/tests/test_trip_tombstones.py`.
- **Mobile unit:** `apps/mobile/src/__tests__/offlinePackage.test.tsx`, run against an in-memory store with the same contract as SQLite, plus the golden fixture.
- **Mobile removal rules:** `apps/mobile/src/offline/__tests__/reconcile.test.ts` (planner, applier, a 400-seed property test that no non-confirming answer removes anything, identity and decision storage), `src/__tests__/tripStatus.test.ts` (status client: every failure mode, timeout), `tripListMissing.test.tsx` and `offlinePrompts.test.tsx` (screens and accessibility), `offlineSqlite.test.ts` (schema upgrades v0→v2 and v1→v2, decisions, retention choices and legacy binding on real SQLite).
- **Mobile access, recovery and retention (WP-OFFLINE-GAPS):** `offlineAccess.test.tsx`, `authSession.test.ts`, `offlineLegacyRecovery.test.tsx`, `offlineRetention.test.tsx`, and the red proofs `offlineAccessRedProof.test.ts` and `offlineRetentionRedProof.test.ts`. Report: [acceptance/offline-gaps/](acceptance/offline-gaps/README.md).
- **Emulator:** `apps/mobile/e2e/offline_phase3.py`; evidence in `docs/acceptance/android/`.
