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
- **Manifest fields:** the trip dates are included for the retention rule. `contains_live_conditions` is always `false`. Maps and audio are declared `not_included` with a reason. `server_instance_id` names the server database that produced the package (see below). It is not part of `package_id`, which addresses content only; the manifest is not signed, so adding it changed no package ids or part hashes.

## Confirmed deletion (server side)
Trips are hard-deleted, so a `404` (or a trip missing from `GET /v1/trips`) cannot tell "the owner deleted it" from "never existed here", "another user's trip" or "the server database was reset". See `docs/adr/0003-confirmed-deletion-tombstones.md`.

- `DELETE /v1/trips/{id}` writes a content-free tombstone (trip id, owner id, `deleted_at`) in the same commit as the delete.
- `GET /v1/trips/{id}/status` (owner-only, same dev auth as the other trip routes, `Cache-Control: no-store`):
  - `200 {"trip_id", "state": "active", "deleted_at": null, "server_instance_id"}` while the trip exists for this owner;
  - `200 {"trip_id", "state": "deleted", "deleted_at": "<ISO 8601 UTC>", "server_instance_id"}` when this owner deleted it on this server;
  - `404 TRIP_NOT_FOUND` otherwise: another user's trip or tombstone, never existed, tombstone purged (400 days), erased by `DELETE /v1/me`, or a reset database. A 404 is never confirmation.
- `server_instance_id` is a random UUID stored once per database (migration `0006`). A reset or different database has a different id. The client should only trust `state: "deleted"` when the id matches the one in the stored package's manifest.
- The mobile rules for acting on these answers are documented by the mobile change.

## On the device
| Concern | Implementation |
|---|---|
| Persistence | App-private SQLite (`offline-packages.db`, WAL, `secure_delete=ON`). There is one package row (`staging` or `active`), and part rows have a foreign key with `ON DELETE CASCADE`. A partial unique index allows at most one active package per trip. |
| Checksums and integrity | SHA-256 and the byte length are verified on download, then again on every read after decryption. A failed read shows nothing (`corrupt`/"damaged") rather than partial data. Before saying "up to date", the app re-checks that the copy is readable. |
| Atomic activation | The old active package is deleted and the staging package promoted in one exclusive transaction, only after every part is verified. A working copy is never replaced by an incomplete one. |
| Interrupted downloads | Verified parts stay in `staging` and are reused ("resumed N part(s)"). A part can only be written into a staged package. Downloads and removals of the same trip are serialised, so neither can leave orphaned parts. Orphans from crashes are swept at start-up. |
| Storage check | Free space must cover twice the package plus a 200 MB reserve, or nothing is written. Android's reported free space includes a device-dependent system reserve apps cannot use; one emulator reported 182 MB while about 30 MB was writable. "Disk full" errors while writing (`SQLITE_FULL`, `ENOSPC`) are also reported as a storage problem, and the existing copy is kept. |
| Protection of private data | Each trip has its own random 256-bit key held by expo-secure-store (Android: encrypted with an Android Keystore key). The manifest (including the trip title) and every part are sealed with AES-256-GCM (`@noble/ciphers` 1.3.0). Each seal uses a random 96-bit nonce, with the trip, package and part as associated data. In clear: ids, state, the trip end date and timestamps. Android backup is disabled. |
| Removal | Each path deletes the trip's rows, truncates the WAL and destroys that trip's key: "Remove offline copy", "Delete trip", the trip disappearing from the server (checked on every online trip-list load, or on a 404), and the retention sweep. "Delete all my data" and "Remove all offline copies from this device" delete every row and destroy every key, even if the database cleanup fails. |
| Retention | Copies are removed 30 days after the trip's last day, checked at every app start. |
| Damaged copies | If a copy cannot be decrypted (for example after a restore without the keystore), it is shown as damaged. The next refresh replaces it. |
| Legacy snapshot | The earlier automatic, unencrypted kv-store snapshot is no longer written and is deleted at app start. |

## Not included
- **Offline maps:** no licensed offline map SDK or provider is configured (no Mapbox/MapLibre package, no tiles licence). This is blocked on a provider and licensing decision.
- **Audio narration:** there are no approved, source-grounded narration scripts and no licensed audio or TTS provider. Narration must cite current facts, which the catalog requires before approval. This is blocked on content approval and a provider.

## Known limits
- Screenshot and app-switcher protection for the bookings view is not implemented.
- iOS backup exclusion is not implemented (no iOS build exists yet).
- Offline copies are not tied to a signed-in account; that matters once real authentication exists.
- The server rebuilds the package for every part request. That is fine for the pilot, but with a paid routing provider the built package should be cached by `package_id`.

## Tests
- **Backend:** `services/api/tests/test_offline_package.py`; confirmed deletion and the server instance id: `services/api/tests/test_trip_tombstones.py`.
- **Mobile unit:** `apps/mobile/src/__tests__/offlinePackage.test.tsx`, run against an in-memory store with the same contract as SQLite, plus the golden fixture.
- **Emulator:** `apps/mobile/e2e/offline_phase3.py`; evidence in `docs/acceptance/android/`.
