# ADR 0003 — Confirmed trip deletion: tombstones and a server instance id

Status: accepted (architect design for WP-OFFLINE, backend half). Date: 2026-12-13. Tombstone retention (400 days) is pending product-owner confirmation.

## Context
The mobile app keeps encrypted offline copies of trips. Until now it removed a copy when the trip was missing from `GET /v1/trips` or a trip route answered 404. That is unsafe: a traveller on the road could lose the only copy of their itinerary because of something that is not a deletion.

`DELETE /v1/trips/{id}` is a hard delete (FK cascades, audit rows removed). Afterwards the server has no record of the trip, so these cases are indistinguishable from the outside:

- the owner deleted the trip (copy should go);
- the trip never existed on this server, or the app points at a different server (copy must stay);
- the server database was rebuilt from scratch or restored from an older backup (copy must stay);
- a bug, a wrong user header, or a partial failure (copy must stay).

The app needs a **positive** signal that this owner deleted this trip on this server.

## Decision
1. **Tombstone table** `trip_tombstones(trip_id PK, owner_id FK users ON DELETE CASCADE, deleted_at)`. No title, dates, bookings or any other trip content. Written in the same transaction and commit as the hard delete, so either both happen or neither does. A repeated delete still answers `404 TRIP_NOT_FOUND` as before. Only the request whose `DELETE` actually removed the trip row (rowcount 1) writes the tombstone and the `trip.deleted` audit event; a concurrent delete that read the trip before the other committed removes nothing and gets the same 404, so `deleted_at` is never rewritten and no second audit event is written.
2. **Server instance id** `server_instance(singleton = 1, instance_id, created_at)`: one random UUID per database, inserted by migration `0006` (databases built with `create_all`, as in tests, get it lazily on first use inside the request's session with `INSERT ... ON CONFLICT DO NOTHING`, committed at once, race-safe). The id changes when the database is rebuilt from scratch (a new migration run or `create_all`) and differs between independently built databases. A backup restore or a clone copies the row, so it **keeps** the id (see Consequences).
3. **`GET /v1/trips/{id}/status`**, owner-authenticated exactly like the other trip routes, `Cache-Control: no-store`:
   - `200 {trip_id, state: "active", deleted_at: null, server_instance_id}` when the trip exists for this owner;
   - `200 {trip_id, state: "deleted", deleted_at, server_instance_id}` when this owner has a tombstone for it that is within the retention window (`deleted_at >= now - TOMBSTONE_TTL`, the same boundary at which the purge removes it, so the 400-day retention holds even if the purge job is not scheduled);
   - otherwise the usual `404 TRIP_NOT_FOUND`, which never reveals whether another user's trip or tombstone exists. The route does not create users.
4. **Offline manifest** carries `server_instance_id`, so a device can check that a "deleted" answer comes from the same database that produced its copy. It is not part of `package_id` (content addressing only; the manifest is not signed).
5. **Retention and erasure:** tombstones are purged 400 days after deletion (`TOMBSTONE_TTL = AUDIT_TTL`) by the existing retention job. `DELETE /v1/me` erases the user's tombstones and writes none for the trips it removes; other devices then get 404 for those trips and must ask the user.

## Rejected alternatives
- **Diffing `GET /v1/trips`.** Absence from a list is the same non-signal as a 404, and it also misfires on partial responses, a wrong server URL or a different user.
- **Treating 404 as deletion.** Delete is hard, so 404 covers never-existed, not-yours (deliberately, to avoid leaking existence) and databases rebuilt from scratch. It cannot be confirmation.
- **The existing `trip.deleted` audit event.** It is stored with `trip_id = NULL` (so the trip's audit rows can be removed with it), so it is not queryable by trip. Making audit rows carry the id and serve as a public signal would mix accountability records with an API contract, and audit rows are deleted by `DELETE /v1/me` for different reasons.
- **Instance id only in a response header.** Headers are easily dropped by proxies and caches and are not part of the typed contract; the id also has to be stored with the package, which the manifest body already does.
- **Instance id only on `/health`.** It would be a separate, unauthenticated request whose answer can come from a different backend than the status answer; carrying it in the same response removes that gap.
- **`410 Gone` for deleted trips.** A status code cannot carry the instance id or `deleted_at` in a typed way, intermediaries and client libraries treat 4xx as errors (inviting the same "error means gone" shortcut), and 410 for a trip would differ from the 404 every other trip route returns for it.

## Consequences
- A small, content-free per-user record survives trip deletion for up to 400 days. It is documented in `docs/PRIVACY.md` and erased by `DELETE /v1/me`.
- After 400 days, after `DELETE /v1/me`, or after the database is rebuilt from scratch, a device can no longer confirm deletion and must ask the user before removing a copy. That is the intended, safe default.
- **Restore or clone keeps the instance id**, so the id alone cannot tell a restored or cloned database from the original. That still cannot cause a false deletion: (1) the device also requires the same API base URL and owner the copy was downloaded from, so a clone served at another URL never matches; (2) a `deleted` answer needs a tombstone, and tombstones are only written by a real owner delete (`DELETE /v1/trips/{id}`) on that data, so a restore or clone can only report deletions that really happened in the history it contains, never invent one; (3) trip ids are server-generated uuid4, so a tombstone cannot belong to a different trip that happens to reuse the id. What a restore can do is make a trip deleted after the backup reappear as `active` (the copy is kept), or a trip created after it answer 404 (the copy is kept and the user asked); both err on the side of keeping data.
- The mobile rules for acting on `active` / `deleted` / 404 / errors belong to the mobile half of WP-OFFLINE.

## Addendum (2026-12-13, WP-OFFLINE-GAPS): tombstone retention and the identity needed to delete
The ADR is not renumbered; this addendum adds to it.

**Status of the 400-day TTL: provisional.** `TOMBSTONE_TTL = AUDIT_TTL = 400 days` remains pending product-owner confirmation.

**Why tombstones exist.** Trip deletion is hard, so after a delete the server has no other record that the trip existed. The tombstone is the only positive signal that "this owner deleted this trip on this server". Without it, a device would have to choose between keeping a deleted trip forever and deleting on a 404, which is unsafe (see Context). 400 days covers a device that stays offline for a whole planning and travel cycle, plus a dispute window. It matches the audit retention.

**Minimal fields.** A tombstone holds `trip_id`, `owner_id` and `deleted_at`. It contains no title, dates, places, bookings or other content. It is not travel history: it says only that a trip id belonged to this owner and was deleted at that time. It is erased by `DELETE /v1/me` (which writes no new tombstones) and through the `owner_id` foreign key's `ON DELETE CASCADE`.

**Expiry and cleanup.** Two mechanisms enforce the same boundary, `deleted_at < now - TOMBSTONE_TTL`:
1. **The purge job** (`app/retention.py`, `scripts/purge_expired.py`) deletes expired tombstones. Scheduling it is a deployment task that is not yet configured.
2. **The `GET /v1/trips/{id}/status` window** ignores a tombstone past that boundary even if the purge has not run. The documented retention therefore holds whether or not the job is scheduled.

**Why an expired tombstone cannot authorize local deletion.** Once a tombstone has expired or been purged, the status route answers `404 TRIP_NOT_FOUND`. That answer is the same as for "never existed here", "another owner's trip", "database rebuilt" and "erased by `DELETE /v1/me`". A 404 is never confirmation, so the device keeps the copy and asks the user. The only cost of expiry is that the device can no longer remove the copy automatically. It never removes data on a weaker signal. The device's own copy is not subject to any age rule either: a trip's age never deletes it (`docs/OFFLINE_PACKAGE.md`, storage recommendation).

**Deletion also requires the verified identity at deletion time.** A `deleted` answer removes a copy only when all of the following hold:
- It comes from the copy's own server identity (same API base URL, owner and instance).
- The app's session is `verified` for that identity (`docs/adr/0004-offline-access-binding.md`).
- Under the per-trip lock, just before the purge, the run re-checks that the session generation is unchanged, the state is still `verified` and the copy is still readable by that identity.

A sign-out, account switch or rejection during the status call cancels the removal. Locked copies (another owner or server, or an unknown identity) are never looked up at all.
