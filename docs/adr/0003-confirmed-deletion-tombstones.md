# ADR 0003 — Confirmed trip deletion: tombstones and a server instance id

Status: accepted (architect design for WP-OFFLINE, backend half). Date: 2026-12-13. Tombstone retention (400 days) is pending product-owner confirmation.

## Context
The mobile app keeps encrypted offline copies of trips. Until now it removed a copy when the trip was missing from `GET /v1/trips` or a trip route answered 404. That is unsafe: a traveller on the road could lose the only copy of their itinerary because of something that is not a deletion.

`DELETE /v1/trips/{id}` is a hard delete (FK cascades, audit rows removed). Afterwards the server has no record of the trip, so these cases are indistinguishable from the outside:

- the owner deleted the trip (copy should go);
- the trip never existed on this server, or the app points at a different server (copy must stay);
- the server database was reset or restored (copy must stay);
- a bug, a wrong user header, or a partial failure (copy must stay).

The app needs a **positive** signal that this owner deleted this trip on this server.

## Decision
1. **Tombstone table** `trip_tombstones(trip_id PK, owner_id FK users ON DELETE CASCADE, deleted_at)`. No title, dates, bookings or any other trip content. Written in the same transaction and commit as the hard delete, so either both happen or neither does. A repeated delete still answers `404 TRIP_NOT_FOUND` as before; a concurrent delete that loses the race also gets 404 rather than a duplicate-key 500.
2. **Server instance id** `server_instance(singleton = 1, instance_id, created_at)`: one random UUID per database, inserted by migration `0006` (databases built with `create_all`, as in tests, get it lazily on first use, race-safe). A reset or different database has a different id.
3. **`GET /v1/trips/{id}/status`**, owner-authenticated exactly like the other trip routes, `Cache-Control: no-store`:
   - `200 {trip_id, state: "active", deleted_at: null, server_instance_id}` when the trip exists for this owner;
   - `200 {trip_id, state: "deleted", deleted_at, server_instance_id}` when this owner has a tombstone for it;
   - otherwise the usual `404 TRIP_NOT_FOUND`, which never reveals whether another user's trip or tombstone exists. The route does not create users.
4. **Offline manifest** carries `server_instance_id`, so a device can check that a "deleted" answer comes from the same database that produced its copy. It is not part of `package_id` (content addressing only; the manifest is not signed).
5. **Retention and erasure:** tombstones are purged 400 days after deletion (`TOMBSTONE_TTL = AUDIT_TTL`) by the existing retention job. `DELETE /v1/me` erases the user's tombstones and writes none for the trips it removes; other devices then get 404 for those trips and must ask the user.

## Rejected alternatives
- **Diffing `GET /v1/trips`.** Absence from a list is the same non-signal as a 404, and it also misfires on partial responses, a wrong server URL or a different user.
- **Treating 404 as deletion.** Delete is hard, so 404 covers never-existed, not-yours (deliberately, to avoid leaking existence) and reset databases. It cannot be confirmation.
- **The existing `trip.deleted` audit event.** It is stored with `trip_id = NULL` (so the trip's audit rows can be removed with it), so it is not queryable by trip. Making audit rows carry the id and serve as a public signal would mix accountability records with an API contract, and audit rows are deleted by `DELETE /v1/me` for different reasons.
- **Instance id only in a response header.** Headers are easily dropped by proxies and caches and are not part of the typed contract; the id also has to be stored with the package, which the manifest body already does.
- **Instance id only on `/health`.** It would be a separate, unauthenticated request whose answer can come from a different backend than the status answer; carrying it in the same response removes that gap.
- **`410 Gone` for deleted trips.** A status code cannot carry the instance id or `deleted_at` in a typed way, intermediaries and client libraries treat 4xx as errors (inviting the same "error means gone" shortcut), and 410 for a trip would differ from the 404 every other trip route returns for it.

## Consequences
- A small, content-free per-user record survives trip deletion for up to 400 days. It is documented in `docs/PRIVACY.md` and erased by `DELETE /v1/me`.
- After 400 days, after `DELETE /v1/me`, or after a database reset, a device can no longer confirm deletion and must ask the user before removing a copy. That is the intended, safe default.
- The mobile rules for acting on `active` / `deleted` / 404 / errors belong to the mobile half of WP-OFFLINE.
